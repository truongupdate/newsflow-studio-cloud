"""Default auto-translate configuration and config load/merge helpers."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.core.stt_presets import DEFAULT_STT_PRESET

DEFAULT_AUTO_TRANSLATE_CONFIG: dict[str, Any] = {
    "target_language": "vi",
    "max_rounds": 10,
    "pass_score": 0.92,
    "ocr_sample_interval": 0.5,
    "bbox_padding": 16,
    "blur_strength": 18,
    "text_remove_mode": "blur",
    "subtitle_position": "auto",
    "subtitle_max_lines": 2,
    "subtitle_max_chars_per_line": 32,
    "tts_speed_min": 1.05,
    "tts_speed_max": 1.18,
    "audio_mode": "ducking_mix",
    "ducking_db": -18,
    "render_crf": 20,
    "audio_bitrate": "192k",
    "asr_model": DEFAULT_STT_PRESET,
    "asr_device": "cpu",
    "voice_sync_pass_score": 0.95,
    "asr_voice_min_segment_duration": 2.1,
    "asr_voice_merge_max_gap": 0.45,
    "asr_voice_merge_max_duration": 5.6,
    "translation_chars_per_second": 11.5,
    "translation_words_per_second": 2.35,
    "translation_max_speech_duration_ratio": 1.05,
    "source_language": "",
    "translation_engine": "",
    "translation_reuse_cache": True,
    "tts_provider": "melo",
    "tts_voice": "vi-VN-NamMinhNeural",
    "tts_reuse_cache": True,
    "reuse_asr_transcript_cache": True,
    "asr_confirm_detected_language": False,
    "reuse_ocr_regions": True,
    "ocr_fast_visual_detector": True,
    "ocr_max_frames": 32,
    "ocr_scan_every_frame": False,
    "ocr_min_confidence": 45.0,
    "ocr_remove_watermarks": True,
    "ocr_parallelism": 4,
    "source_ocr_refine_enabled": False,
    "source_ocr_refine_sample_interval": 0.6,
    "source_ocr_refine_max_frames": 36,
    "source_ocr_refine_min_confidence": 45.0,
    "source_ocr_refine_stt_repair_enabled": True,
    "source_ocr_refine_stt_repair_padding": 0.22,
    "source_ocr_refine_stt_repair_max_segments": 8,
    "strict_bottom_subtitle_blur": False,
    "final_render_max_clean_regions": 48,
    "post_render_ocr_eval": False,
    "render_encoder": "libx264",
    "render_preset": "fast",
    "avoid_intermediate_render": True,
}


def load_or_create_config(output_dir: str | Path) -> dict[str, Any]:
    path = Path(output_dir) / "config.json"
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return _merge_config(data)
        except Exception:
            pass
    config = dict(DEFAULT_AUTO_TRANSLATE_CONFIG)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    return config


def _merge_config(config: dict[str, Any] | None) -> dict[str, Any]:
    merged = dict(DEFAULT_AUTO_TRANSLATE_CONFIG)
    if config:
        merged.update(config)
    return merged
