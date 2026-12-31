"""Backward-compatible facade for the auto-translate pipeline.

The implementation now lives in the :mod:`app.core.auto_translate` package, split
by single responsibility:

- ``auto_translate.text_utils``  - pure helpers (validation, OCR/transcript
  heuristics, geometry, language detection).
- ``auto_translate.defaults``    - default config + load/merge helpers.
- ``auto_translate.models``      - shared dataclasses + translator adapter.
- ``auto_translate.context``     - per-run context shared by stages.
- ``auto_translate.artifacts``   - typed outputs of each stage.
- ``auto_translate.stages``      - probe / asr / translate / tts / render stages.
- ``auto_translate.evaluation``  - the per-round quality gate.
- ``auto_translate.orchestrator``- the round loop wiring the stages together.

This module re-exports the names that existing imports (CLI, workflow runner,
tests) depend on. The module-global collaborators below
(:data:`TranslationEngineManager`, :data:`AppConfig`,
:data:`SegmentTranslatorAdapter`) are intentionally bound here so tests can
monkeypatch ``app.core.auto_translate_video.<name>`` and have the orchestrator
pick the patched value up at call time.
"""
from __future__ import annotations

from app.core.auto_translate.defaults import (
    DEFAULT_AUTO_TRANSLATE_CONFIG,
    _merge_config,
    load_or_create_config,
)
from app.core.auto_translate.models import (
    AutoTranslateRoundConfig,
    AutoTranslateRunResult,
    RoundEvaluation,
    SegmentTranslatorAdapter,
    _format_evaluation_text,
)
from app.core.auto_translate.orchestrator import AutoTranslateVideoLoop

# Re-exported pure helpers (kept importable from this module for compatibility).
from app.core.auto_translate.text_utils import (  # noqa: F401  (public surface / tests)
    _allowed_scripts_for_language,
    _auto_stt_rerun_language,
    _auto_stt_rerun_model,
    _blurred_region_summary,
    _build_transcript_segments_from_ocr_entries,
    _char_script,
    _clean_ocr_caption_text,
    _compact_text_compare,
    _dedupe,
    _detect_video_text_language_summary,
    _detected_text_samples,
    _filter_low_quality_overlapping_ocr_segments,
    _filter_subtitle_regions_for_final_render,
    _final_render_text_remove_mode,
    _final_render_timeline_padding,
    _has_vietnamese_mark,
    _infer_text_language,
    _is_meaningful_char,
    _json_ok_count,
    _json_segment_count,
    _load_text_timeline_entries,
    _looks_bad_translation,
    _merge_transcript_group,
    _merge_transcript_segments_with_ocr_entries,
    _metadata_has_audio,
    _normalize_text_remove_mode,
    _ocr_fallback_text_is_usable,
    _ocr_segment_needs_stt_repair,
    _ocr_segment_quality_score,
    _ocr_text_looks_gibberish,
    _ocr_timeline_entry_dict,
    _partial_translated_segments_error,
    _ratio_score,
    _safe_float_value,
    _safe_name,
    _score_functional_quality,
    _segments_union_duration,
    _should_prefer_ocr_transcript,
    _should_replace_transcript_group_with_ocr,
    _source_output_stem,
    _srt_count,
    _strict_bottom_clean_regions_for_final_render,
    _strict_bottom_subtitle_blur_region,
    _stt_repair_is_better,
    _subtitle_document_to_track,
    _subtitle_matches_target_language,
    _subtitle_srt_valid,
    _text_looks_foreign_to_target,
    _text_region_count,
    _text_removal_count,
    _time_overlap_seconds,
    _timeline_clean_regions_for_final_render,
    _transcript_json_to_document,
    _transcript_segment_dict,
    _transcript_segments_quality_score,
    _translated_segments_json_to_document,
    _trim_stt_repair_context_overlap,
    _valid_audio_file,
    _valid_text_file,
    _valid_transcript_json,
    _valid_translated_json_cache,
    _very_short_text,
    _voice_counts,
    _weighted_ratio_points,
)

# Module-global collaborators kept patchable on this namespace for tests/tools.
from app.core.config import AppConfig
from app.core.translator import TranslationEngineManager
from app.providers.opus_mt_provider import LocalAutoViTranslationProvider

# Keep ``LocalAutoViTranslationProvider`` referenced so legacy
# ``from app.core.auto_translate_video import LocalAutoViTranslationProvider``
# keeps resolving.
_ = LocalAutoViTranslationProvider

__all__ = [
    "AutoTranslateRoundConfig",
    "AutoTranslateRunResult",
    "AutoTranslateVideoLoop",
    "DEFAULT_AUTO_TRANSLATE_CONFIG",
    "RoundEvaluation",
    "SegmentTranslatorAdapter",
    "TranslationEngineManager",
    "AppConfig",
    "load_or_create_config",
    "_merge_config",
    "_format_evaluation_text",
]
