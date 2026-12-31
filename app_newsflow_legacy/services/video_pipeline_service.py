"""Content-to-video pipeline orchestrator (Requirement 20).

File: app/services/video_pipeline_service.py
Purpose: Turn a persisted draft :class:`~app.database.models.video.Video` into a
    finished vertical MP4 by running the ordered stages voice → visuals → render.
    The orchestrator records each stage's render status/progress, assembles a
    :class:`~app.services.render_service.RenderSpec` from the draft's script,
    voice, and visual assets, and delegates the encode to
    :class:`~app.services.render_service.RenderService`. Any stage failure marks
    the video ``FAILED`` (never ``DONE``), preserving Property 14.
Author: NewsFlow AI Team — Content Generation stream
Date: 2026-06-01
"""

from __future__ import annotations

import asyncio
import re
import subprocess
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

from app_newsflow_legacy.core.constants import (
    SCRIPT_DURATION_SECONDS,
    RenderStatus,
    ScriptDuration,
)
from app_newsflow_legacy.core.exceptions import RenderError
from app_newsflow_legacy.core.logging import get_logger, redact_sensitive_text
from app_newsflow_legacy.services.render_service import (
    BODY_SUBTITLE_FONT_SIZE,
    BODY_SUBTITLE_MAX_LINES,
    BODY_SUBTITLE_STROKE_WIDTH,
    DEFAULT_SUBTITLE_SYNC_LEAD_SECONDS,
    HEADLINE_BODY_PAUSE_SECONDS,
    NEWSFLOW_BRAND_COLOR,
    NEWSFLOW_BRAND_LABEL,
    OPENING_OVERLAY_MIN_SECONDS,
    RESOLUTION_DRAFT,
    SAMPLE_NEWS_BRAND_COLOR,
    SAMPLE_NEWS_BRAND_LABEL,
    RenderResult,
    RenderService,
    RenderSpec,
    RenderStylePreset,
    RenderTemplate,
    apply_render_style_preset,
    derive_render_style_profile,
    normalize_headline,
    repair_text_artifacts,
)
from app_newsflow_legacy.services.video_edit_planner import (
    EditPlannerInput,
    VideoEditPlanner,
    apply_edit_plan_to_options,
)
from app_newsflow_legacy.services.video_frame_sampler import VideoFrameSampler
from app_newsflow_legacy.services.video_quality_reviewer import (
    VideoQualityReviewer,
    VideoReviewInput,
    sanitize_review_fixes,
)
from app_newsflow_legacy.services.vietnamese_normalizer import normalize_vietnamese
from app_newsflow_legacy.services.vietnamese_tn import VietnameseTextNormalizer
from app_newsflow_legacy.services.vietnormalizer_adapter import (
    normalize_with_vietnormalizer,
)
from app_newsflow_legacy.services.visual_service import _is_placeholder_visual_url
from app_newsflow_legacy.services.voice_emotion import VoiceEmotionInput, VoiceEmotionPlanner
from app_newsflow_legacy.services.voice_service import (
    VoiceResult,
    VoiceService,
    compute_text_hash,
    voice_pause_cache_text,
)
from app.providers.tts_factory import make_single_provider, provider_output_extension

logger = get_logger(__name__)

_VIETNAMESE_DIACRITIC_RE = re.compile(
    r"[ăâđêôơưáàảãạấầẩẫậắằẳẵặéèẻẽẹếềểễệíìỉĩị"
    r"óòỏõọốồổỗộớờởỡợúùủũụứừửữựýỳỷỹỵ]",
    re.IGNORECASE,
)
_VIETNAMESE_WORD_RE = re.compile(
    r"\b(?:công|an|ngày|lúc|giờ|theo|và|của|trong|người|thành|phố|"
    r"đồng|tỷ|triệu|nghìn|bị|bắt|điều|tra|nguồn|đăng)\b",
    re.IGNORECASE,
)

__all__ = [
    "PipelineProgress",
    "VideoPipelineService",
    "VideoPipelineStore",
    "VideoQualityAttempt",
    "VideoQualityGateState",
    "VisualEnricher",
]

# Progress callback: (stage, fraction in [0, 1]).
PipelineProgress = Callable[[RenderStatus, float], None]


@dataclass(frozen=True)
class VideoQualityAttempt:
    """One post-render review attempt shown in Video Studio."""

    attempt: int
    score: float | None = None
    passed: bool = False
    should_rerender: bool = False
    issues: tuple[str, ...] = ()
    critical_failures: tuple[str, ...] = ()
    suggested_options: dict[str, object] = field(default_factory=dict)
    fallback_reason: str | None = None
    rationale: str = ""


@dataclass(frozen=True)
class VideoQualityGateState:
    """Production quality-gate state for the latest pipeline run of a video."""

    video_id: int
    threshold: float
    score: float | None = None
    passed: bool = False
    publish_ready: bool = False
    issues: tuple[str, ...] = ()
    critical_failures: tuple[str, ...] = ()
    suggested_fixes: dict[str, object] = field(default_factory=dict)
    attempts: tuple[VideoQualityAttempt, ...] = ()
    rerender_attempts: int = 0
    max_rerender_attempts: int = 0
    review_error: str | None = None
    fallback_reason: str | None = None
    final_video_path: str = ""

DEFAULT_OVERLAY_OPTIONS: dict[str, object] = {
    "style_preset": RenderStylePreset.NEWSFLOW_VIRAL_NEWS.value,
    # --- Subtitle: Kenh14-style highlighted captions (per-cue, not per-word) ---
    # Using "classic" with highlight_current_word gives the Kenh14 look while
    # keeping layer count low (~20 cues vs ~150 words). This is the #1 factor
    # in render speed: per-word karaoke creates one ImageClip per spoken word,
    # making MoviePy composite 150+ layers per frame (19min for 60s video).
    # Per-cue subtitles keep it at ~20 layers → renders in 3-5 minutes.
    "subtitles_enabled": True,
    "subtitle_style": "classic",
    "subtitle_position": "lower_safe",
    "subtitle_font_size": BODY_SUBTITLE_FONT_SIZE,
    "subtitle_max_lines": BODY_SUBTITLE_MAX_LINES,
    "subtitle_box": False,
    "subtitle_stroke": True,
    "subtitle_stroke_width": BODY_SUBTITLE_STROKE_WIDTH,
    "subtitle_shadow": True,
    "subtitle_sync_lead_seconds": DEFAULT_SUBTITLE_SYNC_LEAD_SECONDS,
    "subtitle_highlight_color": "#e91e63",
    "subtitle_highlight_current_word": False,
    "karaoke_captions": False,
    # --- Opening: full-screen branded hook card (Kenh14-style) ---
    "headline_card": True,
    "news_banner": False,
    "banner_style": "compact",
    "banner_color": "#e91e63",
    "banner_max_chars": 54,
    "banner_font_size": 32,
    "source_bar_enabled": True,
    "source_bar_position": "top_left",
    "source_bar_opacity": 0.0,
    "source_bar_font_size": 12,
    # --- No progress bar (TikTok UI handles this) ---
    "progress_bar": False,
    "number_popups": False,
    # --- Brand overlay: magenta pill (Kenh14-style) ---
    "branded_overlay_enabled": True,
    "branded_overlay_style": "brand_bug",
    "branded_overlay_label": SAMPLE_NEWS_BRAND_LABEL,
    "branded_overlay_color": SAMPLE_NEWS_BRAND_COLOR,
    "branded_overlay_date_badge": False,
    "branded_overlay_map_background": False,
    # --- Background & motion: reference-style flexible scenes ---
    # The reference clips mix full-frame crops with fit-over-blur shots, then add
    # visible zoom/pan. The backend only uses blur on selected scenes to keep the
    # layer count reasonable.
    "image_fit_mode": "fit_blur",
    "blur_background": True,
    "image_motion_enabled": True,
    "image_motion_style": "slide",
    "zoom_intensity": "gentle",
    "scene_cut_seconds": 3.2,
    "render_quality": "balanced",
    "render_crf": 26,
    "render_bitrate": "4M",
    # MoviePy compositing is CPU-bound; use a fast x264 preset so short clips do
    # not spend minutes on an invisible encode-quality gain.
    "ffmpeg_preset": "ultrafast",
    # Match the reference TikTok/news clips, which are mostly 30fps.
    "fps": 30,
    "audio_ducking": True,
    "music_volume_db": -22,
    "voice_volume_db": -2,
    "sfx_volume_db": -38,
    "hook_sfx": ["hit_soft", "pop"],
    "transition_sfx": ["whoosh_light"],
    "climax_sfx": ["riser_short", "impact_soft"],
    "headline_body_pause_seconds": HEADLINE_BODY_PAUSE_SECONDS,
}

HEADLINE_BODY_DELAY_SCALE = 1.0

# Async port that returns extra LOCAL image paths for an article so the renderer
# can cut between many visuals (article photo + web-searched matches). Given the
# article row and the number of visuals still needed, returns downloaded local
# file paths (never URLs). Best-effort: returns [] on any failure.
VisualEnricher = Callable[[Any, int], Awaitable[list[str]]]

# Async port that downloads a remote image URL to a local file, returning the
# local path or ``None`` on failure. Injectable so tests can avoid real network.
ImageDownloader = Callable[[str], Awaitable["str | None"]]

# Target number of distinct visuals for lively short-news pacing. The
# pipeline tops up to this many via the enricher when the article has fewer.
DEFAULT_TARGET_VISUALS = 8


class VideoPipelineStore(Protocol):
    """Read/update port for a draft video (satisfied by ``VideoRepository``)."""

    async def get_detailed(self, video_id: int) -> Any | None:
        """Return a video with article/script/voice/asset relationships loaded."""
        ...

    async def update_progress(
        self,
        video_id: int,
        *,
        status: RenderStatus,
        progress: float,
        error_message: str | None = ...,
        completed_at: Any | None = ...,
        file_path: str | None = ...,
        duration_sec: float | None = ...,
    ) -> Any | None:
        """Update a video's render status/progress/completion metadata."""
        ...


class AssetLookupPort(Protocol):
    """Read port for an article's visual assets (satisfied by ``ArticleAssetRepository``)."""

    async def list_for_article(self, article_id: int) -> list[Any]:
        """Return the visual asset rows belonging to an article."""
        ...


class VideoPipelineService:
    """Run the voice → visuals → render stages for a draft video (Req 20.1)."""

    def __init__(
        self,
        *,
        video_store: VideoPipelineStore,
        render_service: RenderService,
        voice_service: VoiceService | None = None,
        asset_store: AssetLookupPort | None = None,
        visual_enricher: VisualEnricher | None = None,
        target_visuals: int = DEFAULT_TARGET_VISUALS,
        default_voice_id: str = "default",
        watermark_path: str | None = None,
        media_cache_dir: str | Path | None = None,
        image_downloader: ImageDownloader | None = None,
        edit_planner: VideoEditPlanner | None = None,
        voice_emotion_planner: VoiceEmotionPlanner | None = None,
        quality_reviewer: VideoQualityReviewer | None = None,
        frame_sampler: VideoFrameSampler | None = None,
        text_normalizer: VietnameseTextNormalizer | None = None,
    ) -> None:
        """Initialize the pipeline service.

        Args:
            video_store: Port for loading and updating the draft video.
            render_service: Service performing the actual encode.
            voice_service: Optional voice service; when absent or when a voice
                already exists, the existing track (if any) is reused.
            asset_store: Optional port returning an article's persisted visual
                assets (local paths preferred). When absent, the pipeline falls
                back to the article's ``images`` list.
            visual_enricher: Optional async port that returns extra LOCAL image
                paths (web-searched + downloaded) so the renderer can cut
                between many visuals for livelier pacing.
            target_visuals: Desired number of distinct visuals; the enricher
                tops up to this when the article has fewer.
            default_voice_id: Voice id used when synthesizing a missing track.
            watermark_path: Optional watermark/logo image path for the spec.
            edit_planner: Optional AI/rule-based service that can choose visual
                order, pacing, motion, and overlay decisions before rendering.
            voice_emotion_planner: Optional service that chooses TTS emotion,
                voice id, and pause/emphasis cues before synthesis.
            quality_reviewer: Optional post-render reviewer that can request a
                bounded rerender with safe render-setting fixes.
            frame_sampler: Optional extractor for multiple AI review frames.
            text_normalizer: Optional AI-first Vietnamese text normalizer used to
                turn the narration into a natural spoken form before TTS. When
                absent, the deterministic rule-based normalizer is used.
        """
        self._videos = video_store
        self._render = render_service
        self._voice = voice_service
        self._assets = asset_store
        self._enricher = visual_enricher
        self._edit_planner = edit_planner
        self._voice_emotion_planner = voice_emotion_planner
        self._quality_reviewer = quality_reviewer
        self._frame_sampler = frame_sampler
        self._text_normalizer = text_normalizer
        self._target_visuals = max(1, target_visuals)
        self._default_voice_id = default_voice_id
        self._watermark_path = watermark_path
        self._fallback_paths: dict[str, str] = {}
        self._quality_gate_results: dict[int, VideoQualityGateState] = {}
        self._media_cache_dir = (
            Path(media_cache_dir) if media_cache_dir is not None else Path("output") / "media_cache"
        )
        self._image_downloader = image_downloader

    def latest_quality_gate(self, video_id: int) -> VideoQualityGateState | None:
        """Return the latest post-render quality gate state for ``video_id``."""
        return self._quality_gate_results.get(int(video_id))

    async def run(
        self,
        video_id: int,
        *,
        resolution: str = RESOLUTION_DRAFT,
        voice_id: str | None = None,
        overlay_options: dict[str, object] | None = None,
        visuals_override: list[str] | None = None,
        progress: PipelineProgress | None = None,
    ) -> RenderResult:
        """Run the full content-to-video pipeline for a draft video.

        Args:
            video_id: The draft video id to produce.
            resolution: Target output resolution label.
            voice_id: Optional voice id for synthesis.
            overlay_options: Optional overlay toggles such as
                ``subtitles_enabled``, ``karaoke_captions``, ``blur_background``,
                ``news_banner``, and ``progress_bar``. When omitted, mobile-safe
                subtitles, blur fill, brand bug, tight scene cuts, and audio
                ducking metadata are enabled; persistent banner, progress bar,
                and number popups stay off by default.
            visuals_override: Optional explicit, ordered list of image
                paths/URLs chosen by the operator (the ticked tiles in Video
                Studio). When provided and non-empty, exactly these images are
                rendered instead of auto-resolving the article's assets — so
                unchecking an image keeps it out of the video.
            progress: Optional callback invoked as ``(stage, fraction)``.

        Returns:
            The :class:`RenderResult` for the produced video.

        Raises:
            RenderError: If any stage fails. The video is marked ``FAILED`` and
                never left ``DONE`` on failure (Property 14).
        """
        try:
            video = await self._videos.get_detailed(video_id)
            if video is None:
                raise RenderError(f"Draft video {video_id} not found.")

            script = getattr(video, "script", None)
            if script is None:
                raise RenderError(f"Video {video_id} has no script to render.")
            resolved_overlay_options = dict(overlay_options or {})
            self._quality_gate_results.pop(video_id, None)

            logger.info("Pipeline %d: preparing…", video_id)
            await self._emit(video_id, RenderStatus.PREPARING, 0.05, progress)

            narration = _narration_from_script(script, article=getattr(video, "article", None))
            logger.info("Pipeline %d: generating voiceover…", video_id)
            await self._emit(video_id, RenderStatus.GENERATING_VOICE, 0.15, progress)
            (
                voice_path,
                voice_duration,
                voice_body_start_seconds,
                subtitle_narration,
                spoken_headline,
            ) = await self._resolve_voice(
                video=video,
                script=script,
                narration=narration,
                voice_id=voice_id,
                overlay_options=resolved_overlay_options,
            )
            logger.info("Pipeline %d: voiceover ready (%.1fs).", video_id, voice_duration)

            logger.info("Pipeline %d: collecting visual assets…", video_id)
            await self._emit(video_id, RenderStatus.COLLECTING_ASSETS, 0.4, progress)
            chosen_override = [
                str(v).strip() for v in (visuals_override or []) if str(v or "").strip()
            ]
            if chosen_override:
                # Operator explicitly picked which images to render (the ticked
                # tiles): use exactly those, only localizing/filtering them so
                # the renderer can open them. No auto-resolve, no enrichment.
                logger.info(
                    "Pipeline %d: using %d operator-selected visual(s).",
                    video_id,
                    len(chosen_override),
                )
                visuals = await self._localize_visuals(chosen_override)
                visuals = _filter_placeholder_image_files(visuals)
            else:
                visuals = await self._resolve_visuals(
                    video,
                    narration=narration,
                    allow_enrichment=False,
                )
            fallback_used = False
            logger.info(
                "Pipeline %d: %d visual(s) ready for rendering.",
                video_id,
                len(visuals),
            )
            if not visuals:
                # Never crash on a story with no images: render the voice +
                # subtitles over a generated branded scene pack instead.
                fallback_visuals = self._fallback_backgrounds(
                    article=video.article,
                    narration=narration,
                    count=min(4, max(3, self._target_visuals)),
                )
                if fallback_visuals:
                    visuals = fallback_visuals
                    fallback_used = True
                    logger.info(
                        "Pipeline %d: no images found, using %d generated backgrounds.",
                        video_id,
                        len(fallback_visuals),
                    )
                else:
                    raise RenderError(f"Video {video_id} has no visual assets to render.")

            visuals, resolved_overlay_options = await self._apply_ai_edit_plan(
                video=video,
                narration=narration,
                visuals=visuals,
                voice_duration=voice_duration,
                overlay_options=resolved_overlay_options,
            )

            logger.info("Pipeline %d: rendering video (this is the longest step)…", video_id)
            await self._emit(video_id, RenderStatus.RENDERING, 0.6, progress)
            spec = self._build_spec(
                video=video,
                narration=narration,
                visuals=visuals,
                voice_path=voice_path,
                voice_duration=voice_duration,
                subtitle_narration=subtitle_narration,
                spoken_headline=spoken_headline,
                voice_body_start_seconds=voice_body_start_seconds,
                overlay_options=resolved_overlay_options,
                fallback_used=fallback_used,
            )
            result = await self._render.render(spec, resolution=resolution)
            result = await self._review_and_rerender_if_needed(
                video=video,
                narration=narration,
                visuals=visuals,
                voice_path=voice_path,
                voice_duration=voice_duration,
                subtitle_narration=subtitle_narration,
                spoken_headline=spoken_headline,
                voice_body_start_seconds=voice_body_start_seconds,
                overlay_options=resolved_overlay_options,
                fallback_used=fallback_used,
                resolution=resolution,
                initial_result=result,
            )
        except RenderError as exc:
            await self._fail(video_id, str(exc))
            raise
        except Exception as exc:
            await self._fail(video_id, str(exc))
            raise RenderError(f"Pipeline failed for video {video_id}: {exc}") from exc

        await self._emit(
            video_id,
            RenderStatus.DONE,
            1.0,
            progress,
            file_path=str(result.output_path),
            duration_sec=result.duration_sec,
        )
        logger.info("Pipeline completed for video %s -> %s", video_id, result.output_path)
        return result

    async def _resolve_voice(
        self,
        *,
        video: Any,
        script: Any,
        narration: str,
        voice_id: str | None = None,
        overlay_options: dict[str, object] | None = None,
    ) -> tuple[str, float, float | None, str, str]:
        """Return a usable voice track path and duration for the video.

        Reuses an existing voice row when present; otherwise synthesizes one via
        the voice service when available. Falls back to an estimated duration
        derived from the script when no real track exists.

        For Vietnamese scripts the narration is normalized for speech (numbers,
        dates, percentages, and abbreviations spoken out) *only* for the TTS
        input — the on-screen subtitles keep the original accented text.

        Args:
            video: The draft video row.
            script: The script row.
            narration: The narration text (original, accented; used for subtitles).
            voice_id: Optional voice id override.

        Returns:
            A ``(voice_path, voice_duration, body_start_seconds)`` tuple.
            ``voice_path`` may be an empty string when no audio is available
            (the render still composes visuals + subtitles).
        """
        options = overlay_options or {}
        ai_enabled = _ai_features_enabled(options)
        emotion_enabled = ai_enabled and _bool_option(options.get("voice_emotion_ai"), True)
        existing = getattr(video, "voice", None)
        requested_voice_id = str(voice_id or "").strip()
        requested_provider = _provider_from_voice_choice(requested_voice_id)
        custom_provider_voice = bool(requested_provider)
        custom_provider_emotion = requested_provider == "omnivoice"
        use_emotion_planner = (
            self._voice_emotion_planner is not None
            and emotion_enabled
            and (not custom_provider_voice or custom_provider_emotion)
        )
        target_duration = _target_duration_for_video(video, script)
        article = getattr(video, "article", None)
        base_pause_seconds = _headline_body_pause_seconds(options)
        headline_split = _split_leading_spoken_headline(
            narration,
            _headline_seed_from_script(script, article),
        )
        headline_estimate = (
            _estimated_spoken_duration(headline_split[0]) if headline_split is not None else 0.0
        )
        body_start_seconds = _headline_body_start_seconds(
            target_duration,
            headline_estimate,
            base_pause_seconds,
        )
        pause_seconds = _scaled_headline_body_pause_seconds(base_pause_seconds)
        pause_estimate = pause_seconds
        if headline_split is not None:
            pause_estimate = max(0.0, body_start_seconds - headline_estimate)
        pause_for_voice = bool(
            (pause_seconds > 0.0 or body_start_seconds > 0.0)
            and headline_split is not None
            and not use_emotion_planner
        )
        estimated = _clamp_duration_to_target(
            _estimated_duration(script, narration)
            + (pause_estimate if headline_split is not None else 0.0),
            target_duration,
        )
        headline_spoken = ""
        body_spoken = ""
        subtitle_narration = str(narration or "").strip()
        subtitle_spoken_headline = (
            headline_split[0]
            if headline_split is not None
            else _headline_seed_from_script(script, article)
        )
        if pause_for_voice and headline_split is not None:
            headline_source, body_source = headline_split
            headline_spoken = await self._voice_text(
                script, headline_source, article=article, ai_enabled=ai_enabled
            )
            body_spoken = await self._voice_text(
                script, body_source, article=article, ai_enabled=ai_enabled
            )
            subtitle_narration = " ".join(
                part for part in (headline_source, body_source) if part
            ).strip()
            subtitle_spoken_headline = headline_source
            spoken = voice_pause_cache_text(
                headline_spoken,
                body_spoken,
                pause_seconds,
                body_start_seconds=body_start_seconds,
            )
        else:
            spoken = await self._voice_text(
                script, narration, article=article, ai_enabled=ai_enabled
            )
            headline_seed = _headline_seed_from_script(script, article)
            if headline_seed:
                subtitle_spoken_headline = headline_seed
        final_voice_id = requested_voice_id or self._default_voice_id
        if existing is not None and not use_emotion_planner:
            path = str(getattr(existing, "audio_path", "") or "")
            duration = float(getattr(existing, "duration_sec", 0.0) or 0.0)
            existing_voice_id = str(getattr(existing, "voice_id", "") or "").strip()
            voice_matches = not requested_voice_id or existing_voice_id == requested_voice_id
            if voice_matches and requested_voice_id and self._voice is not None:
                supports_voice = getattr(self._voice, "supports_voice", None)
                if callable(supports_voice):
                    existing_provider = str(getattr(existing, "provider", "") or "").strip()
                    voice_matches = bool(
                        supports_voice(
                            requested_voice_id,
                            provider_name=existing_provider or None,
                        )
                    )
            existing_hash = str(getattr(existing, "text_hash", "") or "").strip()
            hash_voice_id = existing_voice_id or final_voice_id
            expected_hash = compute_text_hash(spoken, hash_voice_id)
            hash_matches = self._voice is None or (
                bool(existing_hash) and existing_hash == expected_hash
            )
            if path and duration > 0 and voice_matches and hash_matches:
                safe_duration = _safe_voice_duration(duration)
                return (
                    path,
                    safe_duration,
                    _clamp_body_start_seconds(
                        body_start_seconds if pause_for_voice else None,
                        safe_duration,
                    ),
                    subtitle_narration,
                    subtitle_spoken_headline,
                )

        if self._voice is None and not custom_provider_voice:
            return (
                "",
                estimated,
                _clamp_body_start_seconds(
                    body_start_seconds if pause_for_voice else None,
                    estimated,
                ),
                subtitle_narration,
                subtitle_spoken_headline,
            )

        if use_emotion_planner and self._voice_emotion_planner is not None:
            title = str(
                getattr(script, "title", "")
                or getattr(article, "title", "")
                or getattr(script, "hook", "")
                or ""
            )
            plan = await self._voice_emotion_planner.plan(
                VoiceEmotionInput(
                    title=title,
                    category=_category_from_article(article),
                    narration=narration,
                    tts_text=spoken,
                    requested_voice_id=final_voice_id,
                    profile=str(options.get("voice_emotion_profile") or "auto"),
                    enabled=emotion_enabled,
                )
            )
            spoken = plan.tts_text
            if custom_provider_voice:
                final_voice_id = _provider_voice_with_emotion(
                    final_voice_id,
                    requested_provider,
                    plan.profile,
                )
            else:
                final_voice_id = plan.voice_id
            logger.info(
                "Pipeline %s: voice emotion profile=%s voice=%s%s.",
                getattr(video, "id", "?"),
                plan.profile,
                final_voice_id,
                f" fallback={plan.fallback_reason}" if plan.fallback_reason else "",
            )
            if pause_seconds > 0.0 or body_start_seconds > 0.0:
                headline_seed = _headline_seed_from_script(script, article)
                planned_split = _split_leading_spoken_headline(
                    spoken,
                    headline_seed,
                )
                if planned_split is not None:
                    headline_spoken, body_spoken = planned_split
                    spoken = voice_pause_cache_text(
                        headline_spoken,
                        body_spoken,
                        pause_seconds,
                        body_start_seconds=body_start_seconds,
                    )
                    pause_for_voice = True
                elif headline_split is not None and not _starts_with_same_speech(
                    spoken, headline_seed
                ):
                    headline_source, _body_source = headline_split
                    headline_spoken = await self._voice_text(
                        script,
                        headline_source,
                        article=article,
                        ai_enabled=ai_enabled,
                    )
                    body_spoken = spoken.strip()
                    if body_spoken:
                        spoken = voice_pause_cache_text(
                            headline_spoken,
                            body_spoken,
                            pause_seconds,
                            body_start_seconds=body_start_seconds,
                        )
                        pause_for_voice = True
        script_id = int(getattr(script, "id", 0) or 0)
        if custom_provider_voice:
            if pause_for_voice:
                logger.warning(
                    "Custom TTS provider does not support exact headline/body pauses; "
                    "falling back to newline pacing."
                )
                spoken = f"{headline_spoken}\n\n{body_spoken}".strip()
            result = await self._generate_provider_voice(
                script_id=script_id,
                text=spoken,
                voice_id=final_voice_id,
                provider_code=requested_provider,
                estimated_duration=estimated,
            )
            duration = result.duration_sec if result.duration_sec > 0 else estimated
            safe_duration = _safe_voice_duration(duration)
            return (
                str(result.audio_path),
                safe_duration,
                _clamp_body_start_seconds(
                    body_start_seconds if pause_for_voice else None,
                    safe_duration,
                ),
                subtitle_narration,
                subtitle_spoken_headline,
            )

        if self._voice is None:
            return (
                "",
                estimated,
                _clamp_body_start_seconds(
                    body_start_seconds if pause_for_voice else None,
                    estimated,
                ),
                subtitle_narration,
                subtitle_spoken_headline,
            )

        generate_with_pause = getattr(self._voice, "generate_with_pause", None)
        if pause_for_voice and callable(generate_with_pause):
            result = await generate_with_pause(
                script_id=script_id,
                headline_text=headline_spoken,
                body_text=body_spoken,
                voice_id=final_voice_id,
                pause_seconds=pause_seconds,
                body_start_seconds=body_start_seconds,
            )
        else:
            if pause_for_voice:
                logger.warning(
                    "Voice service does not support exact headline/body pauses; "
                    "falling back to newline pacing."
                )
                spoken = f"{headline_spoken}\n\n{body_spoken}".strip()
            result = await self._voice.generate(
                script_id=script_id,
                text=spoken,
                voice_id=final_voice_id,
            )
        duration = result.duration_sec if result.duration_sec > 0 else estimated
        safe_duration = _safe_voice_duration(duration)
        result_body_start = getattr(result, "body_start_seconds", None)
        body_start = _clamp_body_start_seconds(result_body_start, safe_duration)
        if body_start is None and pause_for_voice:
            body_start = _clamp_body_start_seconds(body_start_seconds, safe_duration)
        return (
            str(result.audio_path),
            safe_duration,
            body_start,
            subtitle_narration,
            subtitle_spoken_headline,
        )

    async def _generate_provider_voice(
        self,
        *,
        script_id: int,
        text: str,
        voice_id: str,
        provider_code: str,
        estimated_duration: float,
    ) -> VoiceResult:
        """Synthesize provider-prefixed voices such as OmniVoice clones."""
        clean_provider = str(provider_code or "").strip()
        clean_voice = str(voice_id or "").strip()
        text_hash = compute_text_hash(text, clean_voice)
        ext = provider_output_extension(clean_provider).lstrip(".") or "mp3"
        output_dir = self._media_cache_dir / "voices"
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = output_dir / f"{text_hash}.{ext}"
        if output_path.exists() and output_path.stat().st_size > 128:
            duration = await self._probe_generated_audio_duration(
                output_path,
                default=estimated_duration,
            )
            return VoiceResult(
                audio_path=output_path,
                duration_sec=duration,
                size_bytes=output_path.stat().st_size,
                text_hash=text_hash,
                provider=clean_provider,
                cached=True,
            )

        provider = make_single_provider(clean_provider)
        await asyncio.to_thread(
            provider.synthesize,
            text,
            str(output_path),
            voice=clean_voice,
        )
        size = output_path.stat().st_size if output_path.exists() else 0
        if size <= 128:
            raise RenderError(
                f"TTS provider {clean_provider} did not create a valid audio file."
            )
        duration = await self._probe_generated_audio_duration(
            output_path,
            default=estimated_duration,
        )
        logger.info(
            "Pipeline %s: synthesized custom voice via %s voice=%s.",
            script_id,
            clean_provider,
            clean_voice,
        )
        return VoiceResult(
            audio_path=output_path,
            duration_sec=duration,
            size_bytes=size,
            text_hash=text_hash,
            provider=clean_provider,
            cached=False,
        )

    async def _probe_generated_audio_duration(
        self,
        path: Path,
        *,
        default: float,
    ) -> float:
        probe = getattr(self._voice, "_probe_duration_or_zero", None)
        if callable(probe):
            try:
                duration = await probe(path)
                if duration > 0:
                    return float(duration)
            except Exception:
                logger.debug("Voice duration probe via voice service failed.", exc_info=True)
        try:
            proc = await asyncio.to_thread(
                subprocess.run,
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    str(path),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0:
                duration = float((proc.stdout or "").strip() or "0")
                if duration > 0:
                    return duration
        except Exception:
            logger.debug("Voice duration probe via ffprobe failed.", exc_info=True)
        return default

    async def _voice_text(
        self,
        script: Any,
        narration: str,
        *,
        article: Any | None = None,
        ai_enabled: bool = True,
    ) -> str:
        """Return the TTS-ready text for the narration.

        Vietnamese scripts are normalized (numbers/dates/%/abbreviations spoken
        out) so the offline voice reads them naturally; other languages pass
        through unchanged. The on-screen subtitles use the original text, not
        this value.

        When an AI-first :class:`VietnameseTextNormalizer` is configured and AI
        features are enabled, it is used for the best naturalness/context.
        Otherwise the local rule-based normalizer is applied first because it
        carries the project's curated news/TTS rules; ``vietnormalizer`` then
        enriches any remaining words, especially English names and terms.

        Args:
            script: The script row (may provide the language).
            narration: The original narration text.
            article: Article row used as the language fallback for persisted
                script rows, which do not carry their own language column.
            ai_enabled: Whether AI normalization is allowed for this run.

        Returns:
            The text to synthesize.
        """
        if not _should_normalize_vietnamese_voice_text(script, article, narration):
            return narration
        if self._text_normalizer is not None:
            try:
                result = await self._text_normalizer.normalize(
                    narration, enabled=ai_enabled
                )
                if result.text.strip():
                    return result.text
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning(
                    "Pipeline text normalization failed, using deterministic fallback: %s",
                    exc,
                )
        local_normalized = normalize_vietnamese(narration)
        normalized = normalize_with_vietnormalizer(local_normalized)
        if normalized is not None:
            return normalized
        return local_normalized

    async def _resolve_visuals(
        self,
        video: Any,
        *,
        narration: str = "",
        allow_enrichment: bool = True,
    ) -> list[str]:
        """Resolve ordered visual paths/URLs for a draft video.

        Prefers the article's persisted visual assets (fetched through the
        injected asset store so no lazy relationship load is needed), preferring
        local paths over remote URLs. Falls back to the article's ``images`` JSON
        column when no asset store is configured or it returns nothing.

        When a visual enricher is configured and the article has few visuals,
        extra web-searched, locally-downloaded images are appended so the
        renderer can cut between many distinct shots (livelier pacing).

        Args:
            video: The eagerly-loaded draft video row.

        Returns:
            An ordered list of visual paths/URLs (possibly empty).
        """
        article = getattr(video, "article", None)
        article_id = int(getattr(video, "article_id", 0) or 0)

        visuals: list[str] = []
        if self._assets is not None and article_id > 0:
            rows = await self._assets.list_for_article(article_id)
            # Order by origin so the most relevant images come first: the
            # article's own photos, then AI/web matches, then stock. This keeps
            # the video's opening shots tied to the real story.
            _origin_rank = {"article": 0, "ai": 1, "web": 2, "stock": 3}

            def _rank(asset: Any) -> int:
                origin = getattr(asset, "origin", None)
                value = str(getattr(origin, "value", origin) or "").lower()
                return _origin_rank.get(value, 2)

            for asset in sorted(rows, key=_rank):
                asset_type = _asset_type_value(asset)
                if asset_type not in ("", "image", "video"):
                    continue
                is_video = asset_type == "video"
                local = getattr(asset, "local_path", None)
                url = getattr(asset, "url", None)
                origin = _asset_origin_value(asset)
                if not _is_article_render_asset_origin(origin):
                    continue
                if is_video:
                    # Scraped article videos: a downloadable direct clip URL or a
                    # localized file. Streaming playlists/embeds are filtered out
                    # in _localize_visuals because they cannot be opened by the
                    # renderer as a single file.
                    if local and _is_video_visual(local) and Path(str(local)).is_file():
                        visuals.append(str(local))
                    elif url and _is_video_visual(url):
                        visuals.append(str(url))
                    continue
                if local:
                    local_path = str(local)
                    if _requires_existing_local_asset(origin) and not Path(local_path).is_file():
                        logger.warning(
                            "Skipping missing %s visual local path: %s",
                            origin or "asset",
                            local_path,
                        )
                        if url and not _is_placeholder_visual_url(str(url)):
                            visuals.append(str(url))
                        continue
                    if not _is_placeholder_image_file(Path(local_path)):
                        visuals.append(local_path)
                elif url and not _is_placeholder_visual_url(str(url)):
                    visuals.append(str(url))

        # When the assets yielded no still images (e.g. only scraped video
        # clips, or no asset rows at all), fall back to the article's image
        # JSON so the render still has photos to cut between alongside videos.
        if not any(not _is_video_visual(v) for v in visuals):
            visuals.extend(
                img for img in _images_from_article(article) if img not in visuals
            )

        # MoviePy can only open local files, so download any remote image URLs
        # to a local cache. Without this, article images (stored as URLs) are
        # silently dropped and the video renders on a blank background.
        visuals = await self._localize_visuals(visuals)
        visuals = _filter_placeholder_image_files(visuals)

        if allow_enrichment:
            visuals = await self._enrich_visuals(article, visuals)
        else:
            logger.info(
                "Pipeline %s: visual enrichment disabled; using local visuals only.",
                getattr(video, "id", "?"),
            )
        visuals = _promote_opening_hook_visual(visuals)
        return self._augment_sparse_visuals(
            visuals,
            article=article,
            narration=narration,
        )

    def _augment_sparse_visuals(
        self,
        visuals: list[str],
        *,
        article: Any = None,
        narration: str = "",
    ) -> list[str]:
        """Create cheap visual variety when only one or two local visuals exist."""
        target_total = min(max(4, self._target_visuals), 6)
        if len(visuals) >= target_total:
            return visuals
        source = next(
            (
                Path(visual)
                for visual in visuals
                if _is_local_path(str(visual)) and _is_valid_image_file(Path(visual))
            ),
            None,
        )
        if source is None:
            return visuals

        augmented = list(visuals)
        for variant in range(1, target_total + 1):
            if len(augmented) >= target_total:
                break
            reframe = self._reframe_visual(source, variant)
            if reframe and reframe not in augmented:
                augmented.append(reframe)
        # Last-resort only: body scenes should stay close to the source media.
        # Text-heavy generated context cards can look like extra subtitles and
        # may be cropped by motion, so use them only when reframing cannot fill
        # enough scenes.
        if len(augmented) < target_total:
            for card in self._context_visuals(
                source=source,
                article=article,
                narration=narration,
                count=target_total - len(augmented),
            ):
                if len(augmented) >= target_total:
                    break
                if card and card not in augmented:
                    augmented.append(card)
        return augmented

    def _context_visuals(
        self,
        *,
        source: Path,
        article: Any = None,
        narration: str = "",
        count: int = 2,
    ) -> list[str]:
        """Render neutral source-backed news cards for sparse visual stories."""
        paths: list[str] = []
        for variant in range(max(0, min(4, count))):
            card = self._context_visual(
                source=source,
                article=article,
                narration=narration,
                variant=variant,
            )
            if card:
                paths.append(card)
        return paths

    def _context_visual(
        self,
        *,
        source: Path,
        article: Any = None,
        narration: str = "",
        variant: int = 0,
    ) -> str | None:
        """Render one editorial context card on top of the real source visual."""
        try:
            import hashlib

            from PIL import Image, ImageDraw, ImageEnhance, ImageFont
        except ImportError:  # pragma: no cover - Pillow is a dependency
            return None
        try:
            stat = source.stat()
        except OSError:
            return None
        headline, label, detail_lines = _context_card_copy(
            article=article,
            narration=narration,
            variant=variant,
        )
        digest_input = "|".join(
            [
                str(source.resolve()),
                str(stat.st_size),
                str(stat.st_mtime_ns),
                str(variant),
                headline,
                label,
                " ".join(detail_lines),
            ]
        )
        digest = hashlib.sha1(digest_input.encode("utf-8")).hexdigest()[:16]
        out_dir = self._media_cache_dir / "context_cards"
        out_path = out_dir / f"{digest}.jpg"
        if _is_valid_image_file(out_path):
            return str(out_path)

        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            with Image.open(source) as image:
                frame = _cover_crop_image(
                    image.convert("RGB"),
                    variant=variant + 2,
                    size=(1080, 1920),
                )
            frame = ImageEnhance.Contrast(frame).enhance(0.82)
            frame = ImageEnhance.Color(frame).enhance(0.72)
            overlay = Image.new("RGBA", frame.size, (0, 0, 0, 0))
            draw = ImageDraw.Draw(overlay, "RGBA")
            width, height = frame.size
            theme = _fallback_theme(article=article, narration=narration)
            accent = theme["accent"]
            draw.rectangle((0, 0, width, height), fill=(0, 0, 0, 96))
            draw.rectangle((0, 0, width, int(height * 0.12)), fill=(0, 0, 0, 112))
            draw.rectangle((0, int(height * 0.72), width, height), fill=(0, 0, 0, 138))
            _draw_context_pattern(
                draw,
                width=width,
                height=height,
                accent=accent,
                variant=variant,
            )

            label_font = _load_context_font(42, image_font=ImageFont, bold=True)
            source_font = _load_context_font(28, image_font=ImageFont, bold=False)
            headline_font = _load_context_font(68, image_font=ImageFont, bold=True)
            detail_font = _load_context_font(36, image_font=ImageFont, bold=False)
            probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))

            source_obj = getattr(article, "source", None) if article is not None else None
            source_name = str(getattr(source_obj, "name", "") or "NEWSFLOW").strip()
            category = _category_from_article(article).strip()
            meta = " / ".join(part for part in (source_name[:24], category[:24]) if part)
            label_text = label.upper()[:24]
            label_w, label_h, *_ = _context_text_bbox(label_text, draw=probe, font=label_font)
            label_box = (54, 56, 54 + label_w + 42, 56 + label_h + 28)
            draw.rounded_rectangle(label_box, radius=8, fill=(*accent, 238))
            draw.text((75, 70), label_text, font=label_font, fill=(255, 255, 255, 255))
            if meta:
                draw.text((54, label_box[3] + 16), meta.upper(), font=source_font, fill=(230, 235, 236, 230))

            text_x = 70
            max_text_width = width - text_x * 2
            headline_lines = _wrap_context_text(
                headline.upper(),
                max_text_width,
                draw=probe,
                font=headline_font,
            )[:3]
            y = int(height * 0.49)
            for line in headline_lines:
                draw.text(
                    (text_x + 3, y + 4),
                    line,
                    font=headline_font,
                    fill=(0, 0, 0, 170),
                )
                draw.text((text_x, y), line, font=headline_font, fill=(255, 255, 255, 255))
                y += _context_text_bbox(line, draw=probe, font=headline_font)[1] + 14

            detail_y = int(height * 0.755)
            for index, line in enumerate(detail_lines[:3]):
                bullet_y = detail_y + index * 74
                draw.rounded_rectangle(
                    (68, bullet_y + 10, 86, bullet_y + 28),
                    radius=4,
                    fill=(*accent, 235),
                )
                wrapped = _wrap_context_text(
                    line,
                    width - 145,
                    draw=probe,
                    font=detail_font,
                )[:1]
                draw.text(
                    (108, bullet_y),
                    wrapped[0] if wrapped else line,
                    font=detail_font,
                    fill=(245, 248, 250, 238),
                )

            composed = Image.alpha_composite(frame.convert("RGBA"), overlay).convert("RGB")
            composed.save(out_path, format="JPEG", quality=92)
        except Exception as exc:
            logger.warning("Could not create context visual for %s: %s", source, exc)
            return None
        return str(out_path) if _is_valid_image_file(out_path) else None

    def _reframe_visual(self, source: Path, variant: int) -> str | None:
        """Render one vertical crop variant of a local source image."""
        try:
            import hashlib

            from PIL import Image, ImageEnhance
        except ImportError:  # pragma: no cover - Pillow is a dependency
            return None
        try:
            stat = source.stat()
        except OSError:
            return None
        digest_input = f"{source.resolve()}:{stat.st_size}:{stat.st_mtime_ns}:{variant}"
        digest = hashlib.sha1(digest_input.encode("utf-8")).hexdigest()[:16]
        out_dir = self._media_cache_dir / "reframes"
        out_path = out_dir / f"{digest}.jpg"
        if _is_valid_image_file(out_path):
            return str(out_path)

        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            with Image.open(source) as image:
                frame = image.convert("RGB")
                frame = _cover_crop_image(frame, variant=variant, size=(1080, 1920))
                frame = ImageEnhance.Contrast(frame).enhance(1.0 + min(variant, 4) * 0.025)
                frame = ImageEnhance.Color(frame).enhance(1.0 + min(variant, 4) * 0.015)
                frame.save(out_path, format="JPEG", quality=92)
        except Exception as exc:
            logger.warning("Could not create visual reframe for %s: %s", source, exc)
            return None
        return str(out_path) if _is_valid_image_file(out_path) else None

    async def _apply_ai_edit_plan(
        self,
        *,
        video: Any,
        narration: str,
        visuals: list[str],
        voice_duration: float,
        overlay_options: dict[str, object],
    ) -> tuple[list[str], dict[str, object]]:
        """Let the optional AI edit planner adjust pacing and overlays."""
        if not _ai_features_enabled(overlay_options):
            logger.info(
                "Pipeline %s: AI features disabled by settings; skipping auto-edit.",
                getattr(video, "id", "?"),
            )
            return visuals, overlay_options
        if not _bool_option(overlay_options.get("ai_auto_edit_enabled"), True):
            logger.info(
                "Pipeline %s: AI auto-edit disabled by settings.", getattr(video, "id", "?")
            )
            return visuals, overlay_options
        if self._edit_planner is None:
            logger.info(
                "Pipeline %s: AI auto-edit skipped (no planner).", getattr(video, "id", "?")
            )
            return visuals, overlay_options

        article = getattr(video, "article", None)
        source = getattr(article, "source", None) if article is not None else None
        script = getattr(video, "script", None)
        inputs = EditPlannerInput(
            article_title=str(
                getattr(script, "title", "")
                or getattr(article, "title", "")
                or getattr(script, "hook", "")
                or ""
            ),
            article_category=_category_from_article(article),
            source_name=str(getattr(source, "name", "") or ""),
            narration=narration,
            visuals=list(visuals),
            voice_duration=voice_duration,
            mode=str(overlay_options.get("ai_auto_edit_mode") or "balanced"),
            timeout_sec=_float_option(overlay_options.get("ai_auto_edit_timeout_sec"), 45.0),
            current_options=dict(overlay_options),
        )
        try:
            plan = await self._edit_planner.plan(inputs)
        except Exception as exc:  # defensive: planner should fallback itself
            logger.warning("Pipeline %s: AI auto-edit failed: %s", getattr(video, "id", "?"), exc)
            return visuals, overlay_options

        edited_visuals, edited_options = apply_edit_plan_to_options(plan, visuals, overlay_options)
        logger.info(
            "Pipeline %s: AI auto-edit %s (mode=%s, cut=%.1fs, zoom=%s, subtitle=%s, visuals=%d).",
            getattr(video, "id", "?"),
            "fallback" if plan.fallback_reason else "applied",
            inputs.mode,
            plan.scene_cut_seconds,
            plan.zoom_intensity,
            plan.subtitle_position,
            len(edited_visuals),
        )
        if plan.fallback_reason:
            logger.info(
                "Pipeline %s: AI auto-edit fallback reason: %s",
                getattr(video, "id", "?"),
                plan.fallback_reason,
            )
        return edited_visuals, edited_options

    async def _review_and_rerender_if_needed(
        self,
        *,
        video: Any,
        narration: str,
        visuals: list[str],
        voice_path: str,
        voice_duration: float,
        subtitle_narration: str,
        spoken_headline: str,
        voice_body_start_seconds: float | None,
        overlay_options: dict[str, object],
        fallback_used: bool,
        resolution: str,
        initial_result: RenderResult,
    ) -> RenderResult:
        """Run post-render AI review and bounded rerenders with safe fixes."""
        video_id = int(getattr(video, "id", 0) or 0)
        if not _ai_features_enabled(overlay_options):
            logger.info(
                "Pipeline %d: AI features disabled by settings; skipping post-render review.",
                video_id,
            )
            return initial_result
        if not _bool_option(overlay_options.get("ai_review_after_render"), False):
            logger.info("Pipeline %d: AI post-render review disabled by settings.", video_id)
            return initial_result
        if self._quality_reviewer is None:
            logger.info("Pipeline %d: AI post-render review skipped (no reviewer).", video_id)
            return initial_result

        threshold = max(
            50.0,
            min(100.0, _float_option(overlay_options.get("ai_quality_threshold"), 78.0)),
        )
        max_attempts = max(
            0,
            min(3, int(_float_option(overlay_options.get("ai_rerender_attempts"), 0))),
        )
        result = initial_result
        current_options = dict(overlay_options)
        attempts_used = 0
        attempts: list[VideoQualityAttempt] = []

        while True:
            logger.info(
                "Pipeline %d: AI post-render review started (attempt %d/%d).",
                video_id,
                attempts_used,
                max_attempts,
            )
            try:
                review = await self._quality_reviewer.review(
                    VideoReviewInput(
                        video_id=video_id,
                        video_path=str(result.output_path),
                        frame_paths=await self._review_frame_paths(
                            result,
                            video_id=video_id,
                            attempt=attempts_used,
                            max_frames=int(
                                _float_option(
                                    current_options.get("ai_review_frame_count"), 8
                                )
                            ),
                        ),
                        duration_sec=float(result.duration_sec or voice_duration or 0.0),
                        visual_count=0 if fallback_used else len(visuals),
                        attempt=attempts_used,
                        render_options=dict(current_options),
                    )
                )
            except Exception as exc:
                reason = redact_sensitive_text(exc)
                logger.warning("Pipeline %d: AI post-render review failed: %s", video_id, reason)
                self._quality_gate_results[video_id] = VideoQualityGateState(
                    video_id=video_id,
                    threshold=threshold,
                    passed=False,
                    publish_ready=False,
                    attempts=tuple(attempts),
                    rerender_attempts=attempts_used,
                    max_rerender_attempts=max_attempts,
                    review_error=reason,
                    final_video_path=str(result.output_path),
                )
                return result

            issue_text = "; ".join(review.issues[:3]) if review.issues else "none"
            logger.info(
                "Pipeline %d: AI review score %.1f/100 (threshold %.1f), issues: %s.",
                video_id,
                review.score,
                threshold,
                issue_text,
            )
            fixes = sanitize_review_fixes(dict(review.suggested_options))
            critical_failures = _quality_tuple(getattr(review, "critical_failures", []) or [])
            issues = _quality_tuple(getattr(review, "issues", []) or [])
            has_critical_failures = bool(critical_failures)
            passed = bool(float(review.score) >= threshold and not has_critical_failures)
            should_rerender = bool(
                review.should_rerender
                and fixes
                and (review.score < threshold or has_critical_failures)
            )
            attempts.append(
                VideoQualityAttempt(
                    attempt=attempts_used,
                    score=float(review.score),
                    passed=passed,
                    should_rerender=should_rerender,
                    issues=issues,
                    critical_failures=critical_failures,
                    suggested_options=dict(fixes),
                    fallback_reason=review.fallback_reason,
                    rationale=str(review.rationale or ""),
                )
            )
            self._quality_gate_results[video_id] = VideoQualityGateState(
                video_id=video_id,
                threshold=threshold,
                score=float(review.score),
                passed=passed,
                publish_ready=passed,
                issues=issues,
                critical_failures=critical_failures,
                suggested_fixes={} if passed else dict(fixes),
                attempts=tuple(attempts),
                rerender_attempts=attempts_used,
                max_rerender_attempts=max_attempts,
                fallback_reason=review.fallback_reason,
                final_video_path=str(result.output_path),
            )
            if not should_rerender:
                if passed:
                    logger.info("Pipeline %d: AI review accepted current render.", video_id)
                else:
                    logger.info(
                        "Pipeline %d: AI review failed but provided no rerenderable fixes.",
                        video_id,
                    )
                return result
            if attempts_used >= max_attempts:
                logger.info(
                    "Pipeline %d: AI review found fixes but rerender limit is reached.",
                    video_id,
                )
                return result

            attempts_used += 1
            current_options.update(fixes)
            logger.info(
                "Pipeline %d: AI review rerender %d/%d with fixes: %s",
                video_id,
                attempts_used,
                max_attempts,
                fixes,
            )
            spec = self._build_spec(
                video=video,
                narration=narration,
                visuals=visuals,
                voice_path=voice_path,
                voice_duration=voice_duration,
                subtitle_narration=subtitle_narration,
                spoken_headline=spoken_headline,
                voice_body_start_seconds=voice_body_start_seconds,
                overlay_options=current_options,
                fallback_used=fallback_used,
            )
            result = await self._render.render(spec, resolution=resolution)

    async def _review_frame_paths(
        self,
        result: RenderResult,
        *,
        video_id: int,
        attempt: int,
        max_frames: int,
    ) -> list[str]:
        """Return sampled frame paths for AI review, falling back to thumbnail."""
        thumbnail_frames = _review_frame_paths(result)
        if self._frame_sampler is None:
            return thumbnail_frames
        try:
            frames = await self._frame_sampler.sample(
                video_id=video_id,
                video_path=Path(result.output_path),
                duration_sec=float(result.duration_sec or 0.0),
                attempt=attempt,
                max_frames=max_frames,
            )
        except Exception as exc:
            logger.warning(
                "Pipeline %d: AI review frame sampling failed, using thumbnail: %s",
                video_id,
                exc,
            )
            return thumbnail_frames
        if frames:
            logger.info(
                "Pipeline %d: AI review using %d sampled frame(s).",
                video_id,
                len(frames),
            )
            return frames
        return thumbnail_frames

    async def _localize_visuals(self, visuals: list[str]) -> list[str]:
        """Download remote image URLs to local cache files for the renderer.

        Local paths are kept as-is. Remote ``http(s)`` image URLs are fetched
        into :attr:`_media_cache_dir` (keyed by a hash of the URL, so repeat
        renders reuse the file). A URL that fails to download is dropped rather
        than left in the list (the backend would ignore it anyway).

        Args:
            visuals: Ordered visual paths/URLs.

        Returns:
            An ordered list with remote images replaced by local file paths.
        """
        ordered: list[str] = []
        seen: set[str] = set()
        seen_remote_image_variants: set[str] = set()
        remote_image_urls: list[str] = []
        remote_video_urls: list[str] = []
        for visual in visuals:
            text = str(visual or "").strip()
            if not text or text in seen:
                continue
            is_video = _is_video_visual(text)
            if (
                not is_video
                and text.startswith(("http://", "https://"))
                and _is_placeholder_visual_url(text)
            ):
                logger.info("Skipping placeholder visual URL: %s", text[:80])
                continue
            if not is_video and text.startswith(("http://", "https://")):
                variant_key = _remote_image_variant_key(text)
                if variant_key in seen_remote_image_variants:
                    logger.info("Skipping duplicate image variant: %s", text[:80])
                    continue
                seen_remote_image_variants.add(variant_key)
            seen.add(text)
            ordered.append(text)
            if text.startswith(("http://", "https://")):
                if is_video:
                    remote_video_urls.append(text)
                else:
                    remote_image_urls.append(text)

        downloader = self._image_downloader or self._download_image
        semaphore = asyncio.Semaphore(4)

        async def _download_one(url: str) -> tuple[str, str | None]:
            async with semaphore:
                return url, await downloader(url)

        async def _download_one_video(url: str) -> tuple[str, str | None]:
            async with semaphore:
                return url, await self._download_video(url)

        localized: dict[str, str] = {}
        tasks = [_download_one(url) for url in remote_image_urls]
        tasks += [_download_one_video(url) for url in remote_video_urls]
        if tasks:
            downloads = await asyncio.gather(*tasks)
            localized = {url: local for url, local in downloads if local is not None}

        result: list[str] = []
        for visual in ordered:
            if _is_video_visual(visual):
                # A scraped video must end up as a local file the renderer can
                # open; remote clips are downloaded, undownloadable ones dropped.
                if visual.startswith(("http://", "https://")):
                    local = localized.get(visual)
                    if local is not None:
                        result.append(local)
                elif Path(visual).is_file():
                    result.append(visual)
                continue
            if visual.startswith(("http://", "https://")):
                local = localized.get(visual)
                if local is not None and not _is_placeholder_image_file(Path(local)):
                    result.append(local)
                continue
            if not _is_placeholder_image_file(Path(visual)):
                result.append(visual)
        return result

    async def _download_image(self, url: str) -> str | None:
        """Fetch a remote image into the media cache, returning its local path.

        Args:
            url: The remote image URL.

        Returns:
            The cached local file path, or ``None`` on any failure.
        """
        import hashlib
        import html as html_mod

        clean_url = html_mod.unescape(url)
        digest = hashlib.sha1(clean_url.encode("utf-8")).hexdigest()[:16]
        cache_dir = self._media_cache_dir
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:  # pragma: no cover - filesystem edge
            logger.warning("Cannot create media cache dir %s: %s", cache_dir, exc)
            return None

        # Reuse an already-downloaded file only when it is a real image. A prior
        # failed web/AI search may have cached an HTML error page under .jpg,
        # which MoviePy cannot render.
        for existing in cache_dir.glob(f"{digest}.*"):
            if _is_valid_image_file(existing):
                return str(existing)
            try:
                existing.unlink()
            except OSError:
                logger.warning("Could not remove invalid cached image: %s", existing)

        try:
            import httpx

            async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
                response = await client.get(
                    clean_url, headers={"User-Agent": "Mozilla/5.0 NewsFlowAI"}
                )
                response.raise_for_status()
                data = response.content
        except Exception as exc:  # best-effort; a missing image must not crash render
            logger.warning("Failed to download image %s: %s", clean_url[:80], exc)
            return None

        if not data:
            return None
        image = _decode_image(data)
        if image is None:
            logger.warning("Downloaded URL is not an image: %s", clean_url[:80])
            return None
        if _is_probably_placeholder_image(image):
            logger.warning("Downloaded URL looks like a logo/placeholder: %s", clean_url[:80])
            return None
        out_path = cache_dir / f"{digest}.jpg"
        try:
            image.save(out_path, format="JPEG", quality=92)
        except OSError as exc:  # pragma: no cover - filesystem edge
            logger.warning("Failed to cache image %s: %s", out_path, exc)
            return None
        logger.info("Cached remote image -> %s", out_path)
        return str(out_path)

    async def _download_video(self, url: str) -> str | None:
        """Fetch a scraped article video clip into the media cache.

        Direct video files (``.mp4``/``.webm``/``.mov``/...) are downloaded once
        and reused on repeat renders (keyed by a hash of the URL). The clip is
        kept as-is; the renderer mutes its audio and shows it full-frame with no
        zoom/pan/blur, so the narration is read over the video as usual.

        Returns the cached local path, or ``None`` on any failure (a missing
        clip must never crash the render).
        """
        import hashlib
        import html as html_mod

        clean_url = html_mod.unescape(url)
        suffix = Path(clean_url.split("?", 1)[0].split("#", 1)[0]).suffix.lower()
        if suffix not in _VIDEO_VISUAL_EXTENSIONS:
            return None
        digest = hashlib.sha1(clean_url.encode("utf-8")).hexdigest()[:16]
        cache_dir = self._media_cache_dir
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:  # pragma: no cover - filesystem edge
            logger.warning("Cannot create media cache dir %s: %s", cache_dir, exc)
            return None

        for existing in cache_dir.glob(f"{digest}.*"):
            if existing.suffix.lower() in _VIDEO_VISUAL_EXTENSIONS and existing.stat().st_size > 0:
                return str(existing)

        try:
            import httpx

            async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as client:
                response = await client.get(
                    clean_url, headers={"User-Agent": "Mozilla/5.0 NewsFlowAI"}
                )
                response.raise_for_status()
                data = response.content
        except Exception as exc:  # best-effort; a missing clip must not crash render
            logger.warning("Failed to download video %s: %s", clean_url[:80], exc)
            return None

        if not data:
            return None
        out_path = cache_dir / f"{digest}{suffix}"
        try:
            out_path.write_bytes(data)
        except OSError as exc:  # pragma: no cover - filesystem edge
            logger.warning("Failed to cache video %s: %s", out_path, exc)
            return None
        logger.info("Cached scraped video -> %s", out_path)
        return str(out_path)

    async def _enrich_visuals(self, article: Any, visuals: list[str]) -> list[str]:
        """External web visual enrichment is disabled for article-only renders."""
        return visuals

    def _fallback_backgrounds(
        self, *, article: Any = None, narration: str = "", count: int = 4
    ) -> list[str]:
        """Generate a small pack of fallback backgrounds for image-less stories.

        Multiple generated visuals let the render backend cut on narration cues,
        so fallback videos still have short-form pacing instead of one static
        frame behind the entire voiceover.
        """
        paths: list[str] = []
        for variant in range(max(1, min(6, count))):
            path = self._fallback_background(
                article=article,
                narration=narration,
                variant=variant,
            )
            if path:
                paths.append(path)
        return paths

    def _fallback_background(
        self, *, article: Any = None, narration: str = "", variant: int = 0
    ) -> str | None:
        """Generate a category-aware safe background for image-less stories.

        Produces a 1080x1920 vertical gradient PNG in a temp dir so a video can
        always render (voice + subtitles + overlays) even when no article image
        and no web match are available. Cached for the service's lifetime.

        Returns:
            The local PNG path, or None if Pillow is unavailable.
        """
        try:
            import tempfile

            from PIL import Image, ImageDraw
        except ImportError:  # pragma: no cover - Pillow is a dependency
            return None
        theme = _fallback_theme(article=article, narration=narration)
        variant = max(0, int(variant))
        cache_key = f"{theme['key']}_{variant}"
        if cache_key in self._fallback_paths:
            return self._fallback_paths[cache_key]
        width, height = 1080, 1920
        accent = theme["accent"]
        top = _mix_color(theme["top"], accent, min(0.28, variant * 0.08))
        bottom = _mix_color(theme["bottom"], accent, min(0.18, variant * 0.05))
        image = Image.new("RGB", (width, height))
        pixels = image.load()
        if pixels is not None:
            for y in range(height):
                ratio = y / max(height - 1, 1)
                row = tuple(round(top[c] + (bottom[c] - top[c]) * ratio) for c in range(3))
                for x in range(width):
                    pixels[x, y] = row
        draw = ImageDraw.Draw(image, "RGBA")
        _draw_fallback_pattern(
            draw,
            width=width,
            height=height,
            accent=accent,
            key=theme["key"],
            variant=variant,
        )
        out_dir = Path(tempfile.gettempdir()) / "newsflow_fallback"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"{cache_key}_bg.png"
        try:
            image.save(out_path)
        except OSError as exc:  # pragma: no cover - filesystem edge
            logger.warning("Could not write fallback background: %s", exc)
            return None
        self._fallback_paths[cache_key] = str(out_path)
        return self._fallback_paths[cache_key]

    def _build_spec(
        self,
        *,
        video: Any,
        narration: str,
        visuals: list[str],
        voice_path: str,
        voice_duration: float,
        subtitle_narration: str = "",
        spoken_headline: str = "",
        voice_body_start_seconds: float | None = None,
        overlay_options: dict[str, object] | None = None,
        fallback_used: bool = False,
    ) -> RenderSpec:
        """Assemble a :class:`RenderSpec` from the resolved pipeline inputs.

        Args:
            video: The draft video row.
            narration: The narration text (for subtitles).
            visuals: Ordered visual file paths/URLs.
            voice_path: The voice track path (may be empty).
            voice_duration: The voice/estimated duration in seconds.
            overlay_options: Optional overlay toggles; defaults keep subtitles,
                spoken-word highlight, progress bar, and blur fill enabled while
                leaving banner and number popups off.
            fallback_used: Whether the visual list contains the generated
                no-image fallback rather than source/search imagery.

        Returns:
            A populated :class:`RenderSpec`.
        """
        article = getattr(video, "article", None)
        source = getattr(article, "source", None) if article is not None else None
        source_name = str(getattr(source, "name", "") or "")
        script = getattr(video, "script", None)
        raw_headline = str(
            getattr(script, "title", "")
            or getattr(article, "title", "")
            or getattr(script, "hook", "")
            or ""
        )
        headline = normalize_headline(raw_headline)
        category = _category_from_article(article)
        profile = derive_render_style_profile(
            title=headline,
            category=category,
            narration=narration,
            visual_count=0 if fallback_used else len(visuals),
        )
        opts = {**DEFAULT_OVERLAY_OPTIONS, **(overlay_options or {})}
        image_fit_mode = str(opts.get("image_fit_mode", "cover_crop"))
        blur_background = (
            _bool_option(opts.get("blur_background"), False)
            and image_fit_mode == "fit_blur"
        )
        spec = RenderSpec(
            video_id=int(getattr(video, "id", 0) or 0),
            template=_coerce_template(getattr(video, "template", None)),
            visuals=visuals,
            voice_path=voice_path,
            narration=narration,
            voice_duration=voice_duration,
            subtitle_narration=str(subtitle_narration or ""),
            body_start_seconds=voice_body_start_seconds,
            output_dir=_output_dir_option(opts.get("output_dir")),
            watermark_path=self._watermark_path,
            source_name=source_name,
            headline=headline,
            spoken_headline=str(spoken_headline or raw_headline).strip(),
            headline_card=_bool_option(
                opts.get("headline_card"), bool(profile.headline_card)
            ),
            style_profile=profile,
            subtitles_enabled=_bool_option(opts.get("subtitles_enabled"), True),
            subtitle_style=str(opts.get("subtitle_style", "classic")),
            subtitle_position=str(opts.get("subtitle_position", "lower_safe")),
            subtitle_font_size=int(opts.get("subtitle_font_size", BODY_SUBTITLE_FONT_SIZE)),
            subtitle_max_lines=int(opts.get("subtitle_max_lines", BODY_SUBTITLE_MAX_LINES)),
            subtitle_box=_bool_option(opts.get("subtitle_box"), False),
            subtitle_stroke=_bool_option(opts.get("subtitle_stroke"), True),
            subtitle_stroke_width=int(
                opts.get("subtitle_stroke_width", BODY_SUBTITLE_STROKE_WIDTH)
            ),
            subtitle_shadow=_bool_option(opts.get("subtitle_shadow"), True),
            subtitle_sync_lead_seconds=max(
                0.0,
                min(
                    0.5,
                    _float_option(
                        opts.get(
                            "subtitle_sync_lead_seconds",
                            DEFAULT_SUBTITLE_SYNC_LEAD_SECONDS,
                        ),
                        DEFAULT_SUBTITLE_SYNC_LEAD_SECONDS,
                    ),
                ),
            ),
            subtitle_highlight_color=str(opts.get("subtitle_highlight_color", "#ffd60a")),
            subtitle_highlight_current_word=_bool_option(
                opts.get("subtitle_highlight_current_word"), False
            ),
            karaoke_captions=_bool_option(opts.get("karaoke_captions"), False),
            news_banner=_bool_option(opts.get("news_banner"), False),
            banner_style=str(opts.get("banner_style", "compact")),
            banner_color=str(opts.get("banner_color", "#ff7a00")),
            banner_max_chars=int(opts.get("banner_max_chars", 54)),
            banner_font_size=int(opts.get("banner_font_size", 30)),
            source_bar_enabled=_bool_option(opts.get("source_bar_enabled"), True),
            source_bar_position=str(opts.get("source_bar_position", "top_left")),
            source_bar_opacity=float(opts.get("source_bar_opacity", 0.0)),
            source_bar_font_size=int(opts.get("source_bar_font_size", 12)),
            progress_bar=_bool_option(opts.get("progress_bar"), False),
            number_popups=_bool_option(opts.get("number_popups"), False),
            branded_overlay_enabled=_bool_option(
                opts.get("branded_overlay_enabled"), True
            ),
            branded_overlay_style=str(opts.get("branded_overlay_style", "brand_bug")),
            branded_overlay_label=str(opts.get("branded_overlay_label", NEWSFLOW_BRAND_LABEL)),
            branded_overlay_color=str(opts.get("branded_overlay_color", NEWSFLOW_BRAND_COLOR)),
            branded_overlay_date_badge=_bool_option(
                opts.get("branded_overlay_date_badge"), False
            ),
            branded_overlay_map_background=_bool_option(
                opts.get("branded_overlay_map_background"), False
            ),
            image_fit_mode=image_fit_mode,
            blur_background=blur_background,
            image_motion_enabled=_bool_option(opts.get("image_motion_enabled"), False),
            image_motion_style=str(opts.get("image_motion_style", "zoom_slide")),
            zoom_intensity=str(opts.get("zoom_intensity", "strong")),
            scene_cut_seconds=float(opts.get("scene_cut_seconds", 4.0)),
            render_quality=str(opts.get("render_quality", "balanced")),
            render_crf=int(opts.get("render_crf", 26)),
            render_bitrate=str(opts.get("render_bitrate", "4M")),
            ffmpeg_preset=str(opts.get("ffmpeg_preset", "ultrafast")),
            fps=int(opts.get("fps", 30)),
            headline_body_pause_seconds=_headline_body_pause_seconds(opts),
            audio_ducking=_bool_option(opts.get("audio_ducking"), True),
            music_volume_db=int(opts.get("music_volume_db", -24)),
            voice_volume_db=int(opts.get("voice_volume_db", -3)),
            sfx_volume_db=int(opts.get("sfx_volume_db", -40)),
            hook_sfx=_string_list_option(opts.get("hook_sfx"), []),
            transition_sfx=_string_list_option(opts.get("transition_sfx"), []),
            climax_sfx=_string_list_option(
                opts.get("climax_sfx"), []
            ),
        )

        explicit_options = overlay_options or {}
        if not explicit_options or "style_preset" in explicit_options:
            apply_render_style_preset(
                spec,
                opts.get(
                    "style_preset",
                    RenderStylePreset.NEWSFLOW_VIRAL_NEWS.value,
                ),
            )
            _apply_render_option_overrides(spec, explicit_options)
            if _locks_newsflow_fast_render_preset(explicit_options):
                _apply_newsflow_fast_render_preset(spec)
        return spec

    async def _emit(
        self,
        video_id: int,
        stage: RenderStatus,
        fraction: float,
        progress: PipelineProgress | None,
        *,
        file_path: str | None = None,
        duration_sec: float | None = None,
    ) -> None:
        """Persist a stage transition and notify the progress callback.

        Args:
            video_id: The video being produced.
            stage: The new render stage/status.
            fraction: Progress fraction in ``[0, 1]``.
            progress: Optional UI progress callback.
            file_path: Output media path to persist (recorded on completion so
                the UI can open the produced video).
            duration_sec: Final duration to persist, when known.
        """
        from datetime import UTC, datetime

        completed = datetime.now(UTC) if stage.is_terminal else None
        await self._videos.update_progress(
            video_id,
            status=stage,
            progress=fraction,
            completed_at=completed,
            file_path=file_path,
            duration_sec=duration_sec,
        )
        if progress is not None:
            progress(stage, fraction)

    async def _fail(self, video_id: int, message: str = "pipeline failed") -> None:
        """Mark the video failed without raising on a secondary store error.

        Args:
            video_id: The video to mark failed.
            message: The failure message to persist for UI diagnostics.
        """
        try:
            await self._videos.update_progress(
                video_id,
                status=RenderStatus.FAILED,
                progress=0.0,
                error_message=(message or "pipeline failed")[:1000],
            )
        except Exception as exc:  # pragma: no cover - best-effort status write
            logger.warning("Failed to record FAILED status for %s: %s", video_id, exc)


def _narration_from_script(script: Any, *, article: Any | None = None) -> str:
    """Build narration text with the full title spoken before the story.

    Args:
        script: The script row.
        article: Optional article row used as a title fallback.

    Returns:
        The narration text (empty when the script has no parts).
    """
    title = repair_text_artifacts(str(
        getattr(script, "title", "")
        or getattr(article, "title", "")
        or ""
    ))
    parts = [
        repair_text_artifacts(str(getattr(script, "hook", "") or "")),
        repair_text_artifacts(str(getattr(script, "body", "") or "")),
        repair_text_artifacts(str(getattr(script, "ending", "") or "")),
    ]
    story = " ".join(p.strip() for p in parts if p.strip()).strip()
    if not title:
        return story
    if not story:
        return title
    if _starts_with_same_speech(story, title):
        return story
    return f"{_sentence_end(title)} {story}".strip()

def _sentence_end(value: str) -> str:
    """Return text with terminal sentence punctuation for TTS pacing."""
    text = str(value or "").strip()
    if not text or text[-1] in ".!?":
        return text
    return f"{text}."

def _starts_with_same_speech(text: str, prefix: str) -> bool:
    """Return whether text already begins with prefix by speech tokens."""
    prefix_tokens = _speech_tokens(prefix)
    if not prefix_tokens:
        return False
    text_tokens = _speech_tokens(text)
    return text_tokens[: len(prefix_tokens)] == prefix_tokens


def _headline_seed_from_script(script: Any, article: Any | None) -> str:
    """Return the title/hook text that should be treated as the spoken opener."""
    return repair_text_artifacts(str(
        getattr(script, "title", "")
        or getattr(article, "title", "")
        or getattr(script, "hook", "")
        or ""
    ))


def _headline_body_pause_seconds(options: dict[str, object] | None) -> float:
    """Return the configured title-to-body pause, clamped to a natural range."""
    raw = (options or {}).get(
        "headline_body_pause_seconds",
        HEADLINE_BODY_PAUSE_SECONDS,
    )
    try:
        seconds = float(raw or 0.0)
    except (TypeError, ValueError):
        seconds = HEADLINE_BODY_PAUSE_SECONDS
    return max(0.0, min(seconds, 3.0))


def _scaled_headline_body_pause_seconds(seconds: float) -> float:
    """Return the shortened title-to-body pause used by the video pipeline."""
    return max(0.0, float(seconds or 0.0) * HEADLINE_BODY_DELAY_SCALE)


def _headline_body_start_seconds(
    target_duration: float | None,
    headline_duration: float = 0.0,
    pause_seconds: float = HEADLINE_BODY_PAUSE_SECONDS,
) -> float:
    """Return when the body should begin after the opening title card."""
    def _limit(value: float, duration: float | None) -> float:
        if duration is None:
            return max(0.0, value)
        safe_duration = max(0.0, float(duration or 0.0))
        if safe_duration <= 0.0:
            return max(0.0, value)
        return max(0.0, min(value, max(1.0, safe_duration - 0.5)))

    headline = max(0.0, float(headline_duration or 0.0))
    pause = max(0.0, float(pause_seconds or 0.0))
    if headline <= 0.0:
        return _limit(pause, target_duration)

    natural_start = headline + pause * HEADLINE_BODY_DELAY_SCALE
    return _limit(max(OPENING_OVERLAY_MIN_SECONDS, natural_start), target_duration)


def _clamp_body_start_seconds(value: object, total_duration: float) -> float | None:
    """Return a valid body-start timestamp for subtitle timing metadata."""
    try:
        parsed = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    duration = max(0.0, float(total_duration or 0.0))
    if parsed <= 0.0 or duration <= 0.0:
        return None
    return round(min(parsed, duration), 3)


def _estimated_spoken_duration(text: str) -> float:
    """Return a rough spoken duration estimate for a text snippet."""
    words = len(str(text or "").split())
    return max(1.0, round(words / 2.6, 1))


def _split_leading_spoken_headline(
    text: str, headline: str
) -> tuple[str, str] | None:
    """Split ``text`` into leading headline and body when the prefix matches."""
    title_tokens = _speech_tokens(headline)
    if not title_tokens:
        return None
    raw_text = str(text or "")
    matches = list(re.finditer(r"\w+", raw_text, flags=re.UNICODE))
    if len(matches) < len(title_tokens):
        return None

    prefix_tokens: list[str] = []
    for match in matches[: len(title_tokens)]:
        token = _speech_tokens(match.group(0))
        if not token:
            return None
        prefix_tokens.append(token[0])
    if prefix_tokens != title_tokens:
        return None

    cut_at = matches[len(title_tokens) - 1].end()
    while cut_at < len(raw_text) and raw_text[cut_at] in ".!?":
        cut_at += 1
    headline_text = raw_text[:cut_at].strip()
    body_text = raw_text[cut_at:].lstrip(" \t\r\n.,:;!?-\"'()[]")
    if not headline_text or not body_text:
        return None
    return headline_text, body_text

def _speech_tokens(value: str) -> list[str]:
    """Tokenize folded text without depending on punctuation details."""
    folded = _fold_text(value)
    normalized = "".join(ch if ch.isalnum() else " " for ch in folded)
    return [token for token in normalized.split() if token]


_VIDEO_VISUAL_EXTENSIONS: frozenset[str] = frozenset(
    {".mp4", ".mov", ".webm", ".mkv", ".avi"}
)


def _is_video_visual(value: object) -> bool:
    """Return whether a visual entry points at a scraped video clip.

    Detection is by file extension on the path component (query strings are
    stripped first), so both local files and remote CDN URLs are recognized.
    Streaming playlists (``.m3u8``) and embed pages are intentionally excluded:
    they cannot be downloaded as a single renderable file here.
    """
    text = str(value or "").strip()
    if not text:
        return False
    path = text.split("?", 1)[0].split("#", 1)[0].rstrip("/").lower()
    suffix = Path(path).suffix
    return suffix in _VIDEO_VISUAL_EXTENSIONS


def _is_local_path(value: str) -> bool:
    """Return whether a visual entry is a local file path (not a remote URL).

    Args:
        value: A visual path or URL.

    Returns:
        True when ``value`` is not an http(s) URL.
    """
    return bool(value) and not value.lower().startswith(("http://", "https://"))


def _review_frame_paths(result: RenderResult) -> list[str]:
    """Return frame image paths available for AI quality review."""
    thumbnail = getattr(result, "thumbnail_path", None)
    if thumbnail:
        return [str(thumbnail)]
    return []


def _asset_origin_value(asset: Any) -> str:
    """Return a normalized origin value for an asset row-like object."""
    origin = getattr(asset, "origin", None)
    return str(getattr(origin, "value", origin) or "").lower()


def _asset_type_value(asset: Any) -> str:
    """Return a normalized media type value for an asset row-like object."""
    media_type = getattr(asset, "type", "image")
    return str(getattr(media_type, "value", media_type) or "").lower()


def _is_article_render_asset_origin(origin: str) -> bool:
    """Only article-origin assets are allowed into automatic renders."""
    return origin in {"", "article"}


def _requires_existing_local_asset(origin: str) -> bool:
    """Return whether a persisted local asset path must exist before render.

    Real database assets carry an origin. For those, a missing ``local_path`` is
    not renderable and must either fall back to the remote URL or be dropped so
    the pipeline can use its generated fallback background. Unit-test fakes that
    omit ``origin`` keep the historical lightweight behavior.
    """
    return origin in {"article", "ai", "web", "stock"}


def _cover_crop_image(image: Any, *, variant: int, size: tuple[int, int]) -> Any:
    """Resize and crop an image to a vertical frame with varied focal offsets."""
    from PIL import Image

    target_width, target_height = size
    width, height = image.size
    if width <= 0 or height <= 0:
        return image
    zoom = 1.0 + min(max(variant, 0), 4) * 0.025
    scale = max(target_width / width, target_height / height) * zoom
    resized_width = max(target_width, int(width * scale + 0.999))
    resized_height = max(target_height, int(height * scale + 0.999))
    resampling = getattr(Image, "Resampling", Image)
    resized = image.resize((resized_width, resized_height), resampling.LANCZOS)
    horizontal_biases = (0.5, 0.32, 0.68, 0.18, 0.82)
    vertical_biases = (0.5, 0.42, 0.58, 0.32, 0.68)
    h_bias = horizontal_biases[variant % len(horizontal_biases)]
    v_bias = vertical_biases[variant % len(vertical_biases)]
    left = int(max(0, resized_width - target_width) * h_bias)
    top = int(max(0, resized_height - target_height) * v_bias)
    return resized.crop((left, top, left + target_width, top + target_height))

def _promote_opening_hook_visual(visuals: list[str]) -> list[str]:
    """Move the strongest local opener candidate to the front when available."""
    if len(visuals) < 2:
        return visuals
    scored = [(_opening_hook_visual_score(visual), index) for index, visual in enumerate(visuals)]
    best_score, best_index = max(scored, key=lambda item: (item[0], -item[1]))
    first_score = scored[0][0]
    if best_index <= 0 or best_score < first_score + 12.0:
        return visuals
    promoted = visuals[best_index]
    return [promoted, *visuals[:best_index], *visuals[best_index + 1 :]]

def _opening_hook_visual_score(visual: str) -> float:
    """Score a visual for first-frame use using cheap, deterministic signals."""
    path = Path(str(visual))
    if not _is_local_path(str(visual)) or not path.is_file():
        return 0.0
    try:
        from PIL import Image, ImageStat

        with Image.open(path) as image:
            width, height = image.size
            if width <= 0 or height <= 0:
                return 0.0
            preview = image.convert("L").resize((32, 32))
            stat = ImageStat.Stat(preview)
            mean = float(stat.mean[0]) if stat.mean else 0.0
            contrast = float(stat.stddev[0]) if stat.stddev else 0.0
            pixels = list(preview.getdata())
            white_ratio = sum(1 for value in pixels if int(value) >= 235) / max(
                1,
                len(pixels),
            )
    except Exception:
        logger.debug("Brightness/white-ratio analysis failed; treating as 0.", exc_info=True)
        return 0.0

    ratio = float(width) / max(float(height), 1.0)
    megapixels = float(width * height) / 1_000_000.0
    face_ratio = _opening_face_frame_ratio(str(path))
    score = min(30.0, megapixels * 12.0)
    if width >= 900 and height >= 900:
        score += 24.0
    else:
        score -= 22.0
    if 0.45 <= ratio <= 0.85:
        score += 34.0
    elif 0.85 < ratio <= 1.15:
        score += 10.0
    elif ratio >= 1.35:
        score -= 20.0
    if _visual_name_looks_like_capture(path):
        score -= 48.0
    if face_ratio > 0.50:
        score -= 70.0
    elif face_ratio > 0.35:
        score -= 30.0
    if white_ratio > 0.75:
        score -= 60.0
    elif white_ratio > 0.50:
        score -= 35.0
    if contrast < 8.0:
        score -= 18.0
    if mean > 220.0 and contrast < 24.0:
        score -= 28.0
    return score

@lru_cache(maxsize=256)
def _opening_face_frame_ratio(path: str) -> float:
    """Return the largest face size ratio for opener ranking, if cv2 is available."""
    try:
        import cv2  # type: ignore[import-not-found]
    except Exception:
        return 0.0
    try:
        image = cv2.imread(str(path))
        if image is None:
            return 0.0
        height, width = image.shape[:2]
        if width <= 0 or height <= 0:
            return 0.0
        detector_path = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
        detector = cv2.CascadeClassifier(str(detector_path))
        if detector.empty():
            return 0.0
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        min_size = max(24, min(width, height) // 10)
        faces = detector.detectMultiScale(
            gray,
            scaleFactor=1.08,
            minNeighbors=4,
            minSize=(min_size, min_size),
        )
    except Exception:
        logger.debug("Face detection failed; treating face ratio as 0.", exc_info=True)
        return 0.0
    if faces is None or len(faces) == 0:
        return 0.0
    largest = 0.0
    frame_area = float(width * height)
    for _x, _y, face_w, face_h in faces:
        largest = max(
            largest,
            float(face_w) / float(width),
            float(face_h) / float(height),
            float(face_w * face_h) / frame_area,
        )
    return round(largest, 4)

def _visual_name_looks_like_capture(path: Path) -> bool:
    """Return whether a filename is likely a web capture, logo, or context card."""
    stem = path.stem.lower().replace("-", "_").replace(" ", "_")
    keywords = (
        "screenshot",
        "screen_shot",
        "screen",
        "capture",
        "web",
        "homepage",
        "context_card",
        "placeholder",
        "logo",
    )
    return any(keyword in stem for keyword in keywords)

def _is_valid_image_file(path: Path) -> bool:
    """Return whether ``path`` can be opened as an image by Pillow."""
    try:
        from PIL import Image

        with Image.open(path) as image:
            image.verify()
        return True
    except Exception:
        return False


def _filter_placeholder_image_files(visuals: list[str]) -> list[str]:
    """Drop local files that are likely publisher logos/placeholders."""
    return [visual for visual in visuals if not _is_placeholder_image_file(Path(visual))]


def _is_placeholder_image_file(path: Path) -> bool:
    """Return whether an existing local image is unsuitable as a video visual."""
    if not path.is_file() or path.suffix.lower() not in {
        ".jpg",
        ".jpeg",
        ".png",
        ".webp",
        ".bmp",
    }:
        return False
    try:
        from PIL import Image

        with Image.open(path) as image:
            image.load()
            return _is_probably_placeholder_image(image)
    except Exception:
        return False


def _is_probably_placeholder_image(image: Any) -> bool:
    """Detect mostly-empty publisher logo/default images.

    This intentionally targets images that make poor video backgrounds: very
    white, low-detail, logo-like graphics. A real photo with texture/detail will
    not meet the edge/whiteness thresholds.
    """
    try:
        from PIL import ImageFilter, ImageStat

        source = image.convert("RGB")
        sample = source.resize((128, 128))
        pixels = list(sample.getdata())
        white_ratio = sum(
            1 for red, green, blue in pixels if red > 245 and green > 245 and blue > 245
        ) / max(len(pixels), 1)
        if white_ratio < 0.82:
            return False
        edge_mean = ImageStat.Stat(sample.convert("L").filter(ImageFilter.FIND_EDGES)).mean[0]
        return edge_mean < 32
    except Exception:
        logger.debug("Blank-image heuristic failed; treating as not blank.", exc_info=True)
        return False


def _decode_image(data: bytes) -> Any | None:
    """Decode downloaded bytes into an RGB Pillow image suitable for MoviePy."""
    try:
        from io import BytesIO

        from PIL import Image

        with Image.open(BytesIO(data)) as source:
            source.load()
            if source.mode in {"RGBA", "LA", "P"}:
                rgba = source.convert("RGBA")
                background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                background.alpha_composite(rgba)
                return background.convert("RGB")
            return source.convert("RGB")
    except Exception:
        return None


def _context_card_copy(
    *,
    article: Any = None,
    narration: str = "",
    variant: int = 0,
) -> tuple[str, str, list[str]]:
    """Return source-backed copy for a generated context visual."""
    title = _clean_context_text(getattr(article, "title", "") if article is not None else "")
    category = _clean_context_text(_category_from_article(article), max_chars=42)
    sentences = _context_sentences(narration)
    headline = title or (sentences[0] if sentences else "Cap nhat tin moi")
    headline = _clean_context_text(headline, max_chars=82)
    details = [line for line in sentences if _fold_text(line) != _fold_text(headline)]
    if category:
        details.insert(0, f"Chu de: {category}")
    if not details:
        details = ["Thong tin duoc tom tat tu noi dung bai viet"]

    variant_key = variant % 3
    if variant_key == 1:
        label = "Diem can chu y"
        rotated = details[1:] + details[:1]
    elif variant_key == 2:
        label = "Can theo doi"
        rotated = details[2:] + details[:2]
    else:
        label = "Dien bien chinh"
        rotated = details
    clean_details: list[str] = []
    seen: set[str] = set()
    for line in rotated:
        cleaned = _clean_context_text(line, max_chars=76)
        key = _fold_text(cleaned)
        if not cleaned or key in seen:
            continue
        clean_details.append(cleaned)
        seen.add(key)
        if len(clean_details) >= 3:
            break
    while len(clean_details) < 3:
        clean_details.append("Chi tiet se duoc cap nhat theo nguon tin")
    return headline, label, clean_details


def _context_sentences(text: str, *, limit: int = 6) -> list[str]:
    """Split narration into short source-backed lines for context graphics."""
    normalized = " ".join(str(text or "").replace("\n", " ").split())
    if not normalized:
        return []
    sentences: list[str] = []
    current: list[str] = []
    for char in normalized:
        current.append(char)
        if char in ".!?;":
            sentence = _clean_context_text("".join(current))
            if sentence:
                sentences.append(sentence)
            current = []
    if current:
        sentence = _clean_context_text("".join(current))
        if sentence:
            sentences.append(sentence)
    if len(sentences) <= limit:
        return sentences
    return sentences[:limit]


def _clean_context_text(value: Any, *, max_chars: int = 96) -> str:
    """Normalize short on-card text while preserving source wording."""
    text = " ".join(str(value or "").strip().split())
    text = text.strip(" .;:!?,-")
    if len(text) <= max_chars:
        return text
    clipped = text[: max(1, max_chars - 1)].rsplit(" ", 1)[0].strip()
    return (clipped or text[: max_chars - 1]).rstrip(".,;:") + "..."


def _draw_context_pattern(
    draw: Any,
    *,
    width: int,
    height: int,
    accent: tuple[int, int, int],
    variant: int,
) -> None:
    """Draw lightweight editorial linework over a context visual."""
    draw.rectangle((0, 0, 18, height), fill=(*accent, 150))
    draw.line((54, 236, width - 54, 236), fill=(*accent, 120), width=5)
    draw.line((70, int(height * 0.715), width - 70, int(height * 0.715)), fill=(*accent, 120), width=4)
    if variant % 3 == 1:
        for offset in range(-240, width, 210):
            draw.line((offset, 0, offset + 520, height), fill=(255, 255, 255, 18), width=3)
        return
    if variant % 3 == 2:
        for y in (int(height * 0.28), int(height * 0.35), int(height * 0.42)):
            draw.line((width - 360, y, width - 60, y + 36), fill=(*accent, 74), width=8)
        return
    draw.rectangle((54, int(height * 0.30), width - 54, int(height * 0.46)), outline=(*accent, 86), width=4)
    draw.rectangle((54, int(height * 0.46), width - 54, int(height * 0.465)), fill=(*accent, 110))


def _load_context_font(font_size: int, *, image_font: object, bold: bool = True) -> object:
    """Load a Vietnamese-friendly font for generated context visuals."""
    bold_candidates = [
        "C:/Windows/Fonts/Montserrat-Bold.ttf",
        "C:/Windows/Fonts/BeVietnamPro-Bold.ttf",
        "C:/Windows/Fonts/NotoSans-Bold.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "DejaVuSans-Bold.ttf",
    ]
    regular_candidates = [
        "C:/Windows/Fonts/Montserrat-Regular.ttf",
        "C:/Windows/Fonts/BeVietnamPro-Regular.ttf",
        "C:/Windows/Fonts/NotoSans-Regular.ttf",
        "C:/Windows/Fonts/segoeui.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "DejaVuSans.ttf",
    ]
    for candidate in (bold_candidates if bold else regular_candidates):
        try:
            return image_font.truetype(candidate, font_size)  # type: ignore[attr-defined]
        except OSError:
            continue
    return image_font.load_default()  # type: ignore[attr-defined]


def _wrap_context_text(text: str, max_width: int, *, draw: object, font: object) -> list[str]:
    """Greedily wrap generated context-card text."""
    words = str(text or "").split()
    if not words:
        return [""]
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        if _context_text_bbox(candidate, draw=draw, font=font)[0] <= max_width:
            current = candidate
            continue
        lines.append(current)
        current = word
    lines.append(current)
    return lines


def _context_text_bbox(text: str, *, draw: object, font: object) -> tuple[int, int, int, int]:
    """Return text width, height, x offset, and y offset."""
    bbox = draw.textbbox((0, 0), text, font=font)  # type: ignore[attr-defined]
    return (
        int(bbox[2] - bbox[0]),
        int(bbox[3] - bbox[1]),
        int(bbox[0]),
        int(bbox[1]),
    )


def _image_extension(url: str, content_type: str | None) -> str:
    """Choose a sensible image file extension for a downloaded URL.

    Prefers the response's ``Content-Type``; falls back to the URL path's
    extension, then to ``.jpg``.

    Args:
        url: The source image URL.
        content_type: The HTTP ``Content-Type`` header, if any.

    Returns:
        A file extension including the leading dot (e.g. ``".jpg"``).
    """
    mapping = {
        "image/jpeg": ".jpg",
        "image/jpg": ".jpg",
        "image/png": ".png",
        "image/webp": ".webp",
        "image/gif": ".gif",
        "image/bmp": ".bmp",
    }
    if content_type:
        key = content_type.split(";", 1)[0].strip().lower()
        if key in mapping:
            return mapping[key]
    path = url.split("?", 1)[0].lower()
    for ext in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"):
        if path.endswith(ext):
            return ".jpg" if ext == ".jpeg" else ext
    return ".jpg"


def _positive_duration(value: object) -> float | None:
    """Return a positive duration in seconds, or None for unusable values."""
    try:
        seconds = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return seconds if seconds > 0 else None

def _target_duration_for_video(video: Any, script: Any) -> float | None:
    """Return the draft/preset target duration that should cap render length."""
    explicit = _positive_duration(getattr(video, "duration_sec", None))
    if explicit is not None:
        return explicit
    raw_duration = getattr(script, "duration_type", None)
    raw_value = getattr(raw_duration, "value", raw_duration)
    try:
        duration = ScriptDuration(str(raw_value))
    except ValueError:
        return None
    seconds = SCRIPT_DURATION_SECONDS.get(duration)
    return float(seconds) if seconds is not None else None

def _clamp_duration_to_target(duration: float, target: float | None) -> float:
    """Cap duration to the selected draft target without creating zero-length clips."""
    safe_duration = max(1.0, float(duration or 0.0))
    if target is None:
        return safe_duration
    return max(1.0, min(safe_duration, float(target)))

def _safe_voice_duration(duration: float) -> float:
    """Return the real voice duration without cutting spoken content."""
    return max(1.0, float(duration or 0.0))

def _estimated_duration(script: Any, narration: str) -> float:
    """Return a positive duration estimate for the narration.

    Uses the script's persisted ``estimated_duration`` when it is long enough;
    otherwise estimates from the current narration word count at ~2.6
    words/second, with a 1.0s floor.

    Args:
        script: The script row.
        narration: The narration text.

    Returns:
        A positive duration in seconds.
    """
    words = len(narration.split())
    word_estimate = max(1.0, round(words / 2.6, 1))
    stored = getattr(script, "estimated_duration", None)
    if isinstance(stored, int | float) and stored > 0:
        return max(float(stored), word_estimate)
    return word_estimate


def _images_from_article(article: Any) -> list[str]:
    """Collect visual URLs from the article's ``images`` JSON column.

    Safe to call on a detached row: ``images`` is a mapped column, not a lazy
    relationship.

    Args:
        article: The draft video's article row (may be None).

    Returns:
        An ordered list of image URLs (possibly empty).
    """
    visuals: list[str] = []
    images = getattr(article, "images", None) if article is not None else None
    if isinstance(images, list):
        for entry in images:
            if isinstance(entry, str) and entry:
                visuals.append(entry)
            elif isinstance(entry, dict) and isinstance(entry.get("url"), str):
                visuals.append(entry["url"])
    return visuals


def _remote_image_variant_key(url: str) -> str:
    """Return a canonical key for remote image URLs that are resize variants."""
    key = str(url or "").split("?", 1)[0]
    key = re.sub(
        r"^(https?://cdnphoto\.dantri\.com\.vn)/[^/]+=/?",
        r"\1/",
        key,
        flags=re.IGNORECASE,
    )
    key = re.sub(r"/thumb_w/\d+/", "/", key, flags=re.IGNORECASE)
    key = re.sub(r"/thumb/\d+x\d+/", "/", key, flags=re.IGNORECASE)
    key = re.sub(r"/zoom/[^/]+/", "/", key, flags=re.IGNORECASE)
    key = re.sub(r"/crop/[^/]+/", "/", key, flags=re.IGNORECASE)
    key = re.sub(r"/w\d+/", "/", key, flags=re.IGNORECASE)
    return key

def _category_from_article(article: Any) -> str:
    """Return category/tag text suitable for style-profile classification."""
    if article is None:
        return ""
    for name in ("category", "section", "topic"):
        value = getattr(article, name, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    tags = getattr(article, "tags", None)
    if isinstance(tags, list):
        return " ".join(str(tag) for tag in tags if tag)
    return ""


def _should_normalize_vietnamese_voice_text(
    script: Any,
    article: Any | None,
    narration: str,
) -> bool:
    """Return whether narration should pass through Vietnamese TTS TN."""
    script_language = str(getattr(script, "language", "") or "").strip().lower()
    article_language = str(getattr(article, "language", "") or "").strip().lower()
    language = script_language or article_language
    if language:
        return language.startswith("vi")
    return bool(
        _VIETNAMESE_DIACRITIC_RE.search(narration)
        or _VIETNAMESE_WORD_RE.search(narration)
    )


def _coerce_template(value: object) -> RenderTemplate:
    """Coerce a stored template value into a :class:`RenderTemplate`.

    Args:
        value: The stored template value (enum or string).

    Returns:
        The matching :class:`RenderTemplate`, defaulting to TikTok News.
    """
    if isinstance(value, RenderTemplate):
        return value
    try:
        return RenderTemplate(str(getattr(value, "value", value)))
    except ValueError:
        return RenderTemplate.TIKTOK_NEWS


def _locks_newsflow_fast_render_preset(options: dict[str, object]) -> bool:
    """Return whether a selected NewsFlow style should own encode speed knobs."""
    preset = str(getattr(options.get("style_preset"), "value", options.get("style_preset", "")))
    return preset == RenderStylePreset.NEWSFLOW_VIRAL_NEWS.value


def _apply_newsflow_fast_render_preset(spec: RenderSpec) -> None:
    """Keep old UI/render settings from drifting the reference TikTok preset."""
    spec.render_quality = "balanced"
    spec.render_crf = 26
    spec.render_bitrate = "4M"
    spec.ffmpeg_preset = "ultrafast"
    spec.fps = 30


def _apply_render_option_overrides(spec: RenderSpec, options: dict[str, object]) -> None:
    """Apply explicit UI/pipeline render options after a style preset."""
    for key in (
        "subtitles_enabled",
        "subtitle_style",
        "karaoke_captions",
        "subtitle_highlight_current_word",
        "subtitle_position",
        "subtitle_font_size",
        "subtitle_max_lines",
        "subtitle_box",
        "subtitle_stroke",
        "subtitle_stroke_width",
        "subtitle_shadow",
        "subtitle_highlight_color",
        "news_banner",
        "banner_style",
        "banner_color",
        "banner_max_chars",
        "banner_font_size",
        "source_bar_enabled",
        "source_bar_position",
        "source_bar_opacity",
        "source_bar_font_size",
        "progress_bar",
        "number_popups",
        "branded_overlay_enabled",
        "branded_overlay_style",
        "branded_overlay_label",
        "branded_overlay_color",
        "branded_overlay_date_badge",
        "branded_overlay_map_background",
        "image_fit_mode",
        "blur_background",
        "image_motion_enabled",
        "image_motion_style",
        "zoom_intensity",
        "scene_cut_seconds",
        "render_quality",
        "render_crf",
        "render_bitrate",
        "ffmpeg_preset",
        "fps",
        "audio_ducking",
        "music_volume_db",
        "voice_volume_db",
        "sfx_volume_db",
        "hook_sfx",
        "transition_sfx",
        "climax_sfx",
        "headline_card",
        "headline_body_pause_seconds",
    ):
        if key in options:
            value = options[key]
            if key in {"hook_sfx", "transition_sfx", "climax_sfx"}:
                value = _string_list_option(value, getattr(spec, key))
            setattr(spec, key, value)
    spec.blur_background = bool(spec.blur_background) and spec.image_fit_mode == "fit_blur"


def _ai_features_enabled(options: dict[str, object] | None) -> bool:
    """Return the master "use AI" switch (defaults to enabled).

    When disabled, the pipeline skips every optional AI stage (voice emotion,
    auto-edit planning, and post-render review) and relies on deterministic
    rendering only.
    """
    return _bool_option((options or {}).get("ai_features_enabled"), True)


def _bool_option(value: object, default: bool) -> bool:
    """Coerce a persisted/UI setting into a boolean."""
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() not in {"0", "false", "no", "off", "hidden"}
    return bool(value)


def _string_list_option(value: object, default: list[str]) -> list[str]:
    """Coerce a persisted/UI list or comma string into a clean list of labels."""
    if isinstance(value, str):
        items = [part.strip() for part in value.split(",")]
    elif isinstance(value, (list, tuple, set)):
        items = [str(part).strip() for part in value]
    else:
        return list(default)
    return [item for item in items if item]


def _float_option(value: object, default: float) -> float:
    """Coerce a persisted/UI setting into a float."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _quality_tuple(values: object, *, limit: int = 10, max_len: int = 160) -> tuple[str, ...]:
    """Return clean quality-review messages for UI display."""
    if not isinstance(values, list | tuple | set):
        return ()
    cleaned: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if not text:
            continue
        cleaned.append(text[:max_len])
        if len(cleaned) >= limit:
            break
    return tuple(cleaned)


def _output_dir_option(value: object) -> str | None:
    """Return a non-empty output directory string from overlay options."""
    text = str(value or "").strip()
    return text or None


def _fallback_theme(*, article: Any, narration: str) -> dict[str, Any]:
    """Return category-aware colors for generated fallback backgrounds."""
    text = _fold_text(
        " ".join(
            str(part or "")
            for part in (
                getattr(article, "title", "") if article is not None else "",
                _category_from_article(article),
                getattr(article, "summary", "") if article is not None else "",
                narration,
            )
        )
    )
    if any(
        token in text
        for token in ("health", "suc khoe", "y te", "hormone", "pcos", "testosterone")
    ):
        return {
            "key": "health",
            "top": (18, 50, 58),
            "bottom": (8, 20, 24),
            "accent": (56, 207, 165),
        }
    if any(token in text for token in ("thoi tiet", "mua", "bao", "ngap", "nang nong")):
        return {
            "key": "weather",
            "top": (16, 42, 76),
            "bottom": (8, 18, 34),
            "accent": (82, 169, 255),
        }
    if any(token in text for token in ("cong nghe", "ai", "chip", "dien thoai", "internet")):
        return {
            "key": "tech",
            "top": (24, 34, 70),
            "bottom": (10, 12, 28),
            "accent": (89, 211, 255),
        }
    if any(
        token in text
        for token in (
            "giao thong",
            "duong sat",
            "metro",
            "tau",
            "cao toc",
            "xe buyt",
            "xe khach",
        )
    ):
        return {
            "key": "transport",
            "top": (16, 42, 38),
            "bottom": (8, 16, 22),
            "accent": (16, 166, 106),
        }
    if any(token in text for token in ("tai nan", "chay", "canh bao", "khan cap", "tin nong")):
        return {
            "key": "urgent",
            "top": (74, 18, 22),
            "bottom": (25, 10, 14),
            "accent": (255, 88, 68),
        }
    return {
        "key": "default",
        "top": (18, 28, 54),
        "bottom": (8, 10, 20),
        "accent": (255, 122, 0),
    }


def _mix_color(
    base: tuple[int, int, int], accent: tuple[int, int, int], amount: float
) -> tuple[int, int, int]:
    """Blend two RGB colors by ``amount`` while staying in byte range."""
    ratio = max(0.0, min(1.0, float(amount)))
    return tuple(
        max(0, min(255, round(base[index] * (1.0 - ratio) + accent[index] * ratio)))
        for index in range(3)
    )


def _draw_fallback_pattern(
    draw: Any,
    *,
    width: int,
    height: int,
    accent: tuple[int, int, int],
    key: str,
    variant: int = 0,
) -> None:
    """Draw a subtle non-text pattern onto a fallback background."""
    line = (*accent, 46)
    glow = (*accent, 30)
    variant = max(0, int(variant))
    diagonal_shift = (variant % 4) * int(width * 0.05)
    for index in range(7):
        x = int(width * (0.12 + index * 0.14)) + diagonal_shift
        draw.line((x, 0, x - int(width * 0.42), height), fill=(255, 255, 255, 18), width=2)
    if variant % 3 == 1:
        draw.rectangle(
            (int(width * 0.07), int(height * 0.16), int(width * 0.93), int(height * 0.40)),
            fill=(255, 255, 255, 24),
            outline=(*accent, 68),
            width=4,
        )
        draw.rectangle(
            (int(width * 0.07), int(height * 0.40), int(width * 0.93), int(height * 0.42)),
            fill=(*accent, 80),
        )
    elif variant % 3 == 2:
        draw.rectangle((0, int(height * 0.66), width, height), fill=(0, 0, 0, 42))
        for y in (0.70, 0.76, 0.82):
            draw.line(
                (int(width * 0.12), int(height * y), int(width * 0.88), int(height * y)),
                fill=(*accent, 56),
                width=6,
            )
    else:
        draw.rectangle((0, 0, int(width * 0.018), height), fill=(*accent, 120))
    if key == "health":
        for cx, cy, radius in (
            (int(width * 0.18), int(height * 0.20), 90),
            (int(width * 0.82), int(height * 0.28), 120),
            (int(width * 0.74), int(height * 0.74), 150),
        ):
            draw.ellipse(
                (cx - radius, cy - radius, cx + radius, cy + radius),
                outline=line,
                width=8,
            )
            draw.line((cx - radius // 2, cy, cx + radius // 2, cy), fill=glow, width=12)
            draw.line((cx, cy - radius // 2, cx, cy + radius // 2), fill=glow, width=12)
        return
    if key == "weather":
        for offset in range(0, width, 180):
            draw.arc((offset - 160, 220, offset + 260, 620), 205, 340, fill=line, width=7)
        return
    if key == "tech":
        for y in range(220, height - 240, 220):
            draw.line((90, y, width - 90, y + 90), fill=line, width=4)
            for x in (180, 430, 720, 930):
                draw.ellipse((x - 10, y - 10, x + 10, y + 10), fill=glow)
        return
    if key == "transport":
        road_left = int(width * 0.24)
        road_right = int(width * 0.76)
        horizon = int(height * 0.30)
        draw.line((road_left, height, width // 2 - 70, horizon), fill=line, width=9)
        draw.line((road_right, height, width // 2 + 70, horizon), fill=line, width=9)
        for y in range(horizon + 90, height - 120, 190):
            span = int((y - horizon) * 0.16)
            draw.line((width // 2 - span, y, width // 2 + span, y), fill=glow, width=10)
        return
    for radius in (180, 320, 500):
        draw.ellipse(
            (
                width // 2 - radius,
                int(height * 0.32) - radius,
                width // 2 + radius,
                int(height * 0.32) + radius,
            ),
            outline=line,
            width=5,
        )


_TTS_VOICE_PROVIDER_PREFIXES = {
    "edge",
    "elevenlabs",
    "fpt",
    "melo",
    "nghitts",
    "omnivoice",
    "piper",
}

def _provider_from_voice_choice(voice_id: str) -> str:
    """Return the provider prefix embedded in a modern voice choice."""
    raw = str(voice_id or "").strip()
    if ":" not in raw:
        return ""
    prefix = raw.split(":", 1)[0].strip().lower()
    return prefix if prefix in _TTS_VOICE_PROVIDER_PREFIXES else ""

_OMNIVOICE_EMOTION_PROFILES = {
    "urgent",
    "warm",
    "serious",
    "dramatic",
    "calm_explainer",
    "happy",
    "sad",
    "surprised",
    "whisper",
}

def _provider_voice_with_emotion(voice_id: str, provider_code: str, profile: str) -> str:
    """Attach provider-specific emotion metadata without replacing the voice."""
    clean_voice = str(voice_id or "").strip()
    clean_provider = str(provider_code or "").strip().lower()
    clean_profile = str(profile or "").strip().lower()
    if (
        not clean_voice
        or clean_provider != "omnivoice"
        or clean_profile not in _OMNIVOICE_EMOTION_PROFILES
    ):
        return clean_voice
    base_voice = clean_voice.split("|emotion=", 1)[0].strip()
    return f"{base_voice}|emotion={clean_profile}"

def _fold_text(value: str) -> str:
    """Lowercase and strip Vietnamese accents for local keyword checks."""
    normalized = unicodedata.normalize("NFD", value.casefold().replace("đ", "d"))
    return "".join(ch for ch in normalized if unicodedata.category(ch) != "Mn")
