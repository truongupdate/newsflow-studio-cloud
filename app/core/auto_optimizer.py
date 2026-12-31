from __future__ import annotations

import copy
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from app.core.cache_manager import write_json


@dataclass(slots=True)
class AutoFixResult:
    fixes: list[str] = field(default_factory=list)
    detected_errors: list[str] = field(default_factory=list)
    predicted_causes: list[str] = field(default_factory=list)
    old_config: dict[str, Any] = field(default_factory=dict)
    new_config: dict[str, Any] = field(default_factory=dict)
    rollback: bool = False
    rollback_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def optimize_quality_for_this_video(
    config: dict[str, Any], evaluation: Any, attempt: int
) -> tuple[dict[str, Any], AutoFixResult]:
    old_config = copy.deepcopy(config)
    new_config = copy.deepcopy(config)
    result = AutoFixResult(old_config=old_config)
    problems = _problems(evaluation)

    if _has(
        problems,
        "localization_reject",
        "translation_not_accepted",
        "segments failed translation",
        "failed translation",
        "semantic_anchor_loss",
        "rewrite_created_fragment",
        "ban dich",
        "translation",
    ):
        result.detected_errors.append("translation/localization gate rejected")
        result.predicted_causes.append("bad translated_segments cache, provider output, or duration rewrite cut meaning")
        new_config["translation_reuse_cache"] = False
        new_config["translation_engine"] = _next_translation_engine_for_retry(
            str(new_config.get("translation_engine") or "auto")
        )
        new_config["translation_max_speech_duration_ratio"] = min(
            1.6,
            max(1.18, float(new_config.get("translation_max_speech_duration_ratio") or 1.05) + 0.08),
        )
        new_config["translation_chars_per_second"] = max(
            12.5, float(new_config.get("translation_chars_per_second") or 11.5)
        )
        new_config["translation_words_per_second"] = max(
            2.55, float(new_config.get("translation_words_per_second") or 2.35)
        )
        result.fixes.append(
            "retry translation with fresh cache, fallback engine, and looser timing to preserve meaning"
        )

    if _has(problems, "không có audio", "output không có audio", "mất âm"):
        result.detected_errors.append("output không có audio")
        result.predicted_causes.append("audio mapping/filter_complex chưa đúng hoặc final audio rỗng")
        new_config["audio_mode"] = "ducking_mix"
        new_config["audio_bitrate"] = "192k"
        result.fixes.append("sửa audio mapping: ép ducking_mix + aac 192k")

    if _has(problems, "voice lệch", "timestamp", "duration voice"):
        result.detected_errors.append("voice lệch timestamp")
        result.predicted_causes.append("voice segment dài/ngắn hơn cửa sổ phụ đề")
        new_config["tts_speed_min"] = min(1.22, float(new_config.get("tts_speed_min") or 1.05) + 0.03)
        new_config["tts_speed_max"] = min(1.35, float(new_config.get("tts_speed_max") or 1.18) + 0.05)
        new_config["subtitle_max_chars_per_line"] = max(
            24, int(new_config.get("subtitle_max_chars_per_line") or 32) - 4
        )
        result.fixes.append("căn lại voice theo segment, tăng nhẹ speed voice và chia câu dài hơn")

    if _score(evaluation, "voice_sync_score") < 55 and _score(evaluation, "voice_sync_score") > 0:
        result.detected_errors.append("voice dài/ngắn hơn timeline")
        result.predicted_causes.append("TTS chưa fit từng segment")
        new_config["translation_max_speech_duration_ratio"] = max(
            0.72, float(new_config.get("translation_max_speech_duration_ratio") or 0.84) - 0.04
        )
        result.fixes.append("giảm tỷ lệ speech duration để dịch ngắn hơn và giữ timeline gốc")

    if _has(problems, "phụ đề mới", "subtitle", "burn"):
        result.detected_errors.append("phụ đề mới chưa xác nhận xuất hiện")
        result.predicted_causes.append("ASS/SRT path hoặc subtitles filter/font chưa ổn")
        new_config["subtitle_position"] = "bottom"
        new_config["subtitle_max_lines"] = 2
        result.fixes.append("kiểm tra subtitle ASS/SRT, đặt subtitle bottom và render lại")

    if _has(problems, "chữ gốc", "blur", "ocr"):
        result.detected_errors.append("chữ gốc còn lộ")
        result.predicted_causes.append("bbox OCR hẹp hoặc blur chưa đủ mạnh")
        new_config["bbox_padding"] = min(48, int(new_config.get("bbox_padding") or 16) + 8)
        new_config["blur_strength"] = min(60, int(new_config.get("blur_strength") or 18) + 8)
        new_config["text_remove_mode"] = "blur"
        result.fixes.append("tăng OCR blur padding, tăng blur strength, dùng overlay/box nếu retry vẫn lộ")

    if _has(problems, "duration output lệch"):
        result.detected_errors.append("duration output lệch lớn")
        result.predicted_causes.append("audio/voice bị cắt hoặc filter làm đổi timeline")
        new_config["keep_source_timeline"] = True
        result.fixes.append("giữ timeline video gốc, chỉ căn audio/voice theo video")

    if _has(problems, "render lỗi", "encoder", "ffmpeg"):
        result.detected_errors.append("render/encoder lỗi")
        result.predicted_causes.append("GPU encoder/filter không tương thích")
        new_config["render_encoder"] = "libx264"
        new_config["render_preset"] = "veryfast" if attempt >= 2 else "medium"
        result.fixes.append("fallback libx264 + aac và lưu command lỗi")

    if _has(problems, "frame đen", "đen"):
        result.detected_errors.append("video đen màn hình")
        result.predicted_causes.append("mapping video stream hoặc filter_complex sai")
        new_config["force_video_map"] = "0:v:0"
        new_config["render_encoder"] = "libx264"
        result.fixes.append("kiểm tra mapping video stream và render lại bằng CPU encoder")

    if not result.fixes:
        result.fixes.append("không có lỗi chất lượng cụ thể; retry giữ config và dùng lại cache")
    result.new_config = new_config
    return new_config, result


def optimize_speed_for_this_video(
    config: dict[str, Any], performance: Any, evaluation: Any, attempt: int
) -> tuple[dict[str, Any], AutoFixResult]:
    old_config = copy.deepcopy(config)
    new_config = copy.deepcopy(config)
    result = AutoFixResult(old_config=old_config)
    quality_score = _score(evaluation, "quality_score")
    if quality_score < 85:
        result.detected_errors.append("quality_score dưới 85, không tối ưu tốc độ")
        result.predicted_causes.append("lỗi chất lượng cần sửa trước để không che giấu lỗi output")
        result.fixes.append("bỏ qua speed optimize vì chất lượng chưa đạt")
        result.new_config = new_config
        return new_config, result

    bottlenecks = _list(performance, "bottlenecks") or [
        item.get("step") for item in _list(performance, "slowest_steps") if isinstance(item, dict)
    ]
    if "ocr_detect" in bottlenecks or "blur_old_text" in bottlenecks:
        new_config["ocr_sample_interval"] = min(1.8, float(new_config.get("ocr_sample_interval") or 0.5) + 0.25)
        new_config["ocr_fast_visual_detector"] = True
        new_config["ocr_max_frames"] = min(16, max(6, int(new_config.get("ocr_max_frames") or 16)))
        new_config["reuse_ocr_regions"] = True
        result.detected_errors.append("OCR/blur quá chậm")
        result.predicted_causes.append("OCR đang quét nhiều frame hoặc vùng quá rộng")
        result.fixes.append("cache OCR region, ưu tiên vùng subtitle, giảm số frame OCR nhưng giữ blur nếu còn chữ")

    if "srt_generate" in bottlenecks and quality_score >= 90:
        new_config["source_ocr_refine_enabled"] = False
        result.detected_errors.append("STT/SRT cham")
        result.predicted_causes.append("dang chay them OCR refine nguon du khong can thiet voi audio da ro")
        result.fixes.append("tat OCR refine nguon sau khi STT da dat quality de tang toc retry")

    if "tts" in bottlenecks or "voice_sync" in bottlenecks:
        new_config["tts_reuse_cache"] = True
        new_config["tts_cache_segments_only"] = True
        result.detected_errors.append("TTS/voice sync chậm")
        result.predicted_causes.append("retry tạo lại toàn bộ voice dù text/voice chưa đổi")
        result.fixes.append("cache TTS theo hash text + voice + speed, chỉ tạo lại segment lỗi")

    if "translate" in bottlenecks:
        new_config["translation_reuse_cache"] = True
        result.detected_errors.append("dịch chậm")
        result.predicted_causes.append("retry gọi lại dịch khi SRT/config dịch không đổi")
        result.fixes.append("cache bản dịch theo hash SRT + ngôn ngữ + config")

    if "render" in bottlenecks or _score(performance, "speed_ratio") > 5:
        preset = str(new_config.get("render_preset") or "medium").lower()
        new_config["render_preset"] = _faster_preset(preset)
        new_config["render_crf"] = min(
            23, max(18, int(new_config.get("render_crf") or 20) + (1 if attempt >= 2 else 0))
        )
        new_config["avoid_intermediate_render"] = True
        result.detected_errors.append("render chậm")
        result.predicted_causes.append("preset chậm hoặc re-encode trung gian nhiều lần")
        result.fixes.append("dùng preset nhanh hơn, gom filter vào một pass, CRF giữ trong vùng chất lượng")

    if not result.fixes:
        result.fixes.append("speed acceptable hoặc chưa xác định bottleneck; giữ config")
    result.new_config = new_config
    return new_config, result


def write_auto_fix_log(
    path: str | Path, *, attempt: int, quality: AutoFixResult | None, speed: AutoFixResult | None
) -> None:
    write_json(
        path,
        {
            "attempt": attempt,
            "quality_fixes": quality.to_dict() if quality else {},
            "speed_fixes": speed.to_dict() if speed else {},
        },
    )


def rollback_speed_config(
    previous_config: dict[str, Any], attempted_config: dict[str, Any], reason: str
) -> tuple[dict[str, Any], AutoFixResult]:
    result = AutoFixResult(
        old_config=attempted_config,
        new_config=previous_config,
        rollback=True,
        rollback_reason=reason,
        fixes=["rollback cấu hình speed optimize vì quality_score tụt dưới ngưỡng"],
        detected_errors=["speed optimize làm giảm chất lượng"],
        predicted_causes=["preset/CRF/giảm OCR quá mạnh ảnh hưởng output"],
    )
    return copy.deepcopy(previous_config), result


def _faster_preset(value: str) -> str:
    order = ["veryslow", "slow", "medium", "fast", "veryfast", "ultrafast"]
    if value not in order:
        return "veryfast"
    return order[min(len(order) - 1, order.index(value) + 1)]


def _next_translation_engine_for_retry(current: str) -> str:
    value = str(current or "auto").strip().lower() or "auto"
    order = ["ninerouter", "google_web", "local_auto_vi", "opus_to_vi", "argos", "auto"]
    aliases = {
        "groq": "ninerouter",
        "openai_compatible": "ninerouter",
        "high_quality_api": "ninerouter",
        "api": "ninerouter",
        "ai": "ninerouter",
        "gemini": "ninerouter",
        "openai": "ninerouter",
    }
    if value in aliases:
        return aliases[value]
    if value not in order:
        return "ninerouter"
    return order[min(len(order) - 1, order.index(value) + 1)]

def _problems(evaluation: Any) -> list[str]:
    if isinstance(evaluation, dict):
        return [str(item) for item in evaluation.get("problems") or []]
    return [str(item) for item in getattr(evaluation, "problems", []) or []]


def _has(problems: list[str], *markers: str) -> bool:
    lowered = " | ".join(problems).lower()
    return any(marker.lower() in lowered for marker in markers)


def _score(obj: Any, name: str) -> float:
    value = obj.get(name, 0) if isinstance(obj, dict) else getattr(obj, name, 0)
    try:
        return float(value or 0)
    except Exception:
        return 0.0


def _list(obj: Any, name: str) -> list[Any]:
    value = (obj.get(name) or []) if isinstance(obj, dict) else (getattr(obj, name, []) or [])
    return list(value) if isinstance(value, list) else []
