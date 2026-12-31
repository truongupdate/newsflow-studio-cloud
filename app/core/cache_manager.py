from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from app.core.config import AppConfig
from app.core.render.ffmpeg_builder import resolve_encoder_for_hardware_accel
from app.core.stt_presets import DEFAULT_STT_PRESET

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".flv", ".wmv"}


@dataclass(slots=True)
class VideoCacheSnapshot:
    cache_used: list[str]
    cache_missed: list[str]
    skipped_steps: list[str]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class VideoCacheManager:
    """Keeps the per-video cache layout stable across attempts."""

    def __init__(self, video_path: str | Path, video_dir: str | Path):
        self.video_path = Path(video_path)
        self.video_dir = Path(video_dir)
        self.cache_dir = self.video_dir / "cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def snapshot_before_attempt(self) -> VideoCacheSnapshot:
        expected = {
            "ffprobe": self.cache_dir / "ffprobe.json",
            "source_srt": self.cache_dir / "source.srt",
            "translated_srt": self.cache_dir / "translated.srt",
            "translated_ass": self.cache_dir / "translated.ass",
            "voice_segments": self.cache_dir / "voice_segments",
            "tts_cache_index": self.cache_dir / "tts_cache_index.json",
            "ocr_regions": self.cache_dir / "ocr_regions.json",
            "subtitle_regions": self.cache_dir / "subtitle_regions.json",
            "synced_audio": self.cache_dir / "synced_audio.wav",
            "render_plan": self.cache_dir / "render_plan.json",
        }
        used: list[str] = []
        missed: list[str] = []
        for name, path in expected.items():
            if path.exists() and (not path.is_file() or path.stat().st_size > 0):
                used.append(name)
            else:
                missed.append(name)
        return VideoCacheSnapshot(cache_used=used, cache_missed=missed, skipped_steps=[])

    def write_original_info(self, info: dict[str, Any]) -> None:
        write_json(self.video_dir / "original_info.json", info)
        write_json(self.cache_dir / "ffprobe.json", info)

    def write_saved_config(self, config: dict[str, Any]) -> None:
        write_json(self.video_dir / "saved_config_used.json", config)

    def sync_from_workflow_root(self, workflow_root: str | Path) -> None:
        root = Path(workflow_root)
        round_subtitle = root / "work" / "round_01" / "subtitle"
        round_tts = root / "work" / "round_01" / "tts"
        round_text = root / "work" / "round_01" / "text_processing"
        copies = [
            (round_subtitle / "source.srt", self.cache_dir / "source.srt"),
            (round_subtitle / "translated.srt", self.cache_dir / "translated.srt"),
            (round_subtitle / "translated.ass", self.cache_dir / "translated.ass"),
            (round_subtitle / "subtitle_target.srt", self.cache_dir / "subtitle_target.srt"),
            (round_subtitle / "subtitle_target.ass", self.cache_dir / "subtitle_target.ass"),
            (round_tts / "voice_timeline.json", self.cache_dir / "tts_cache_index.json"),
            (round_tts / "full_voice_track.wav", self.cache_dir / "synced_audio.wav"),
            (round_text / "text_regions.json", self.cache_dir / "ocr_regions.json"),
            (round_text / "text_region_timeline.json", self.cache_dir / "ocr_regions.json"),
            (round_text / "ocr_text_detections.json", self.cache_dir / "ocr_text_detections.json"),
            (round_text / "subtitle_regions.json", self.cache_dir / "subtitle_regions.json"),
        ]
        for source, target in copies:
            copy_if_exists(source, target)
        if round_tts.exists():
            voice_dir = self.cache_dir / "voice_segments"
            voice_dir.mkdir(parents=True, exist_ok=True)
            for path in round_tts.rglob("*"):
                if path.is_file() and path.suffix.lower() in {".wav", ".mp3", ".aac", ".m4a"}:
                    target = voice_dir / path.name
                    if path.resolve() != target.resolve():
                        shutil.copy2(path, target)
        write_json(
            self.cache_dir / "render_plan.json",
            {
                "workflow_root": str(root),
                "shared_cache_dir": str(self.cache_dir),
                "source_video": str(self.video_path),
            },
        )


def scan_videos(folder: str | Path) -> list[Path]:
    root = Path(folder)
    if not root.exists() or not root.is_dir():
        return []
    return sorted(path for path in root.iterdir() if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS)


def safe_video_stem(path: str | Path, *, limit: int = 36) -> str:
    source = Path(path)
    normalized = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in source.stem)
    normalized = "_".join(part for part in normalized.split("_") if part).strip("_") or "video"
    digest = hashlib.sha1(str(source).encode("utf-8", errors="ignore")).hexdigest()[:8]
    if len(normalized) > limit:
        normalized = normalized[:limit].rstrip("_")
    return f"{normalized}_{digest}"


def copy_if_exists(source: str | Path, target: str | Path) -> bool:
    src = Path(source)
    if not src.exists() or not src.is_file() or src.stat().st_size <= 0:
        return False
    dst = Path(target)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return True


def write_json(path: str | Path, data: dict[str, Any] | list[Any]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def read_json(path: str | Path, default: Any = None) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def file_sha1(path: str | Path, *, chunk_size: int = 1024 * 1024) -> str:
    """Băm SHA1 toàn bộ nội dung file.

    Dùng cho nơi cần toàn vẹn nội dung thật sự (vd dedupe upload).
    Với video lớn nên cân nhắc :func:`fast_file_signature` cho cache nội bộ.
    """
    digest = hashlib.sha1()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


# Phiên bản định dạng chữ ký nhanh; tăng khi đổi cách lấy mẫu để cache cũ tự miss.
FAST_SIGNATURE_VERSION = 2


def fast_file_signature(
    path: str | Path,
    *,
    sample_size: int = 2 * 1024 * 1024,
    full: bool = False,
    chunk_size: int = 1024 * 1024,
) -> str:
    """Chữ ký nhanh, ổn định cho cache nội bộ mà không cần băm toàn bộ file.

    Cấu thành: kích thước file + mtime (ns) + SHA1 của 3 đoạn mẫu (đầu/giữa/cuối,
    mỗi đoạn ``sample_size`` byte). Tránh đọc cả vài trăm MB/GB mỗi lần kiểm tra cache.

    - ``size`` hoặc ``mtime`` đổi -> chuỗi trả về đổi -> cache miss.
    - cùng ``size`` + ``mtime`` + nội dung mẫu -> chuỗi giống nhau -> cache hit.

    Khi ``full=True`` (hoặc file đủ nhỏ để đọc trọn vẹn) sẽ băm toàn bộ để an toàn,
    trả về dạng ``full:<size>:<sha1>`` (không phụ thuộc mtime vì nội dung là tuyệt đối).
    Ngược lại trả về ``fastN:<size>:<mtime_ns>:<sha1_mẫu>``.
    """
    source = Path(path)
    stat = source.stat()
    size = int(stat.st_size)

    # File nhỏ (hoặc yêu cầu an toàn): băm trọn vẹn, lấy nội dung làm chuẩn.
    if full or size <= sample_size * 3:
        return f"full:{size}:{file_sha1(source, chunk_size=chunk_size)}"

    digest = hashlib.sha1()
    offsets = (
        0,
        max(0, size // 2 - sample_size // 2),
        max(0, size - sample_size),
    )
    with source.open("rb") as handle:
        for offset in offsets:
            handle.seek(offset)
            digest.update(handle.read(sample_size))
    return f"fast{FAST_SIGNATURE_VERSION}:{size}:{int(stat.st_mtime_ns)}:{digest.hexdigest()}"


def workflow_payload_from_saved_config(config: AppConfig) -> dict[str, Any]:
    saved = config.ui_tab_settings.get("AddSubtitleTab", {}) if isinstance(config.ui_tab_settings, dict) else {}
    payload = {
        "create_srt_if_needed": _saved_value(saved, "create_srt_if_needed", True),
        "translate_if_needed": _saved_value(saved, "translate_if_needed", True),
        "tts_if_needed": _saved_value(saved, "tts_if_needed", True),
        "cover_old_subtitle": _saved_value(saved, "cover_old", True),
        "burn_subtitle": _saved_value(saved, "burn_subtitle", True),
        "use_voice": _saved_value(saved, "use_voice", True),
        "stt_model": _saved_value(saved, "stt_speed", config.whisper_model or DEFAULT_STT_PRESET),
        "stt_language": _saved_value(saved, "stt_language", "") or None,
        "translation_language": _saved_value(saved, "translation_language", "Tiếng Việt"),
        "translation_engine": _saved_value(saved, "translation_engine", config.translation_default_engine or "auto"),
        "tts_voice": _saved_value(saved, "tts_voice", config.default_voice_preset),
        "tts_rate": _saved_value(saved, "tts_speed", "+12%"),
        "tts_pitch": _saved_value(saved, "tts_pitch", "+4Hz"),
        "tts_parallelism": int(_saved_value(saved, "tts_parallelism", 2) or 2),
        "ocr_sample_count": int(_saved_value(saved, "ocr_sample_count", 8) or 8),
        "ocr_scan_every_frame": _saved_value(saved, "ocr_scan_every_frame", False),
        "ocr_min_confidence": float(_saved_value(saved, "ocr_min_confidence", 45.0) or 45.0),
        "ocr_blur_strength": int(_saved_value(saved, "ocr_blur_strength", 34) or 34),
        "ocr_remove_watermarks": _saved_value(saved, "ocr_remove_watermarks", True),
        "ocr_tesseract_path": _saved_value(saved, "ocr_tesseract_path", ""),
        "ocr_mask_enabled": _saved_value(saved, "ocr_mask_enabled", True),
        "crf": int(_saved_value(saved, "crf", 20) or 20),
        "render_speed": _saved_value(saved, "render_speed", "balanced"),
        "subtitle_max_chars": int(_saved_value(saved, "subtitle_max_chars", 32) or 32),
        "subtitle_max_lines": int(_saved_value(saved, "subtitle_max_lines", 2) or 2),
    }
    return payload


def auto_translate_config_from_payload(payload: dict[str, Any], app_config: AppConfig) -> dict[str, Any]:
    provider, voice = split_tts_voice_choice(str(payload.get("tts_voice") or app_config.default_voice_preset))
    if not provider:
        provider = "nghitts" if app_config.nghitts_enabled else (app_config.tts_provider or "melo")
    target_language = _target_language_code(str(payload.get("translation_language") or "Tiếng Việt"))
    crf = int(payload.get("crf") or 20)
    render_speed = str(payload.get("render_speed") or "balanced").lower()
    preset = {"fast": "veryfast", "balanced": "medium", "quality": "slow"}.get(render_speed, render_speed or "medium")
    sample_count = max(1, int(payload.get("ocr_sample_count") or 8))
    ocr_scan_every_frame = bool(payload.get("ocr_scan_every_frame", False))
    ocr_min_confidence = max(10.0, min(95.0, float(payload.get("ocr_min_confidence") or 45.0)))
    ocr_max_frames = 0 if ocr_scan_every_frame else max(8, min(32, sample_count * 4))
    requested_encoder = str(payload.get("encoder") or "")
    render_encoder = resolve_encoder_for_hardware_accel(
        getattr(app_config, "render_hardware_accel", "auto"),
        app_config.ffmpeg_path,
        requested_encoder=requested_encoder,
    )
    return {
        "target_language": target_language,
        "translation_engine": str(
            payload.get("translation_engine") or app_config.translation_default_engine or "auto"
        ).strip().lower()
        or "auto",
        "source_language": str(payload.get("stt_language") or ""),
        "asr_model": str(payload.get("stt_model") or app_config.whisper_model or DEFAULT_STT_PRESET),
        "asr_device": "cpu",
        "tts_provider": provider,
        "tts_voice": voice or app_config.default_voice_preset,
        "audio_mode": "ducking_mix" if payload.get("use_voice", True) else "subtitles_only",
        "render_preset": preset,
        "render_encoder": render_encoder,
        "render_crf": max(16, min(28, crf)),
        "audio_bitrate": "192k",
        "reuse_asr_transcript_cache": True,
        "translation_reuse_cache": True,
        "tts_reuse_cache": True,
        "asr_confirm_detected_language": False,
        "source_ocr_refine_enabled": False,
        "source_ocr_refine_min_confidence": ocr_min_confidence,
        "ocr_fast_visual_detector": bool(payload.get("ocr_fast_visual_detector", True)),
        "ocr_max_frames": ocr_max_frames,
        "ocr_scan_every_frame": ocr_scan_every_frame,
        "ocr_min_confidence": ocr_min_confidence,
        "ocr_remove_watermarks": bool(payload.get("ocr_remove_watermarks", True)),
        "ocr_parallelism": 4,
        "ocr_sample_interval": max(0.35, min(1.6, 6.0 / sample_count)),
        "bbox_padding": max(12, min(40, int(payload.get("ocr_blur_strength") or 24))),
        "blur_strength": max(18, min(60, int(payload.get("ocr_blur_strength") or 34))),
        "final_render_max_clean_regions": max(48, min(96, int(payload.get("final_render_max_clean_regions") or 48))),
        "strict_bottom_subtitle_blur": False,
        "subtitle_max_chars_per_line": max(22, min(60, int(payload.get("subtitle_max_chars") or 32))),
        "subtitle_max_lines": max(1, min(2, int(payload.get("subtitle_max_lines") or 2))),
    }


def split_tts_voice_choice(choice: str) -> tuple[str, str]:
    value = (choice or "").strip()
    aliases = {
        "nghi-tts": "nghitts",
        "nghi": "nghitts",
        "edge-tts": "edge",
    }
    for prefix in (
        "nghitts",
        "nghi-tts",
        "nghi",
        "melo",
        "piper",
        "edge",
        "edge-tts",
        "fpt",
        "elevenlabs",
        "system",
        "custom",
    ):
        marker = f"{prefix}:"
        if value.lower().startswith(marker):
            provider = aliases.get(prefix, prefix)
            return provider, value[len(marker) :].strip()
    if value.count("-") >= 2 and value.endswith("Neural"):
        return "edge", value
    return "", value


def _saved_value(saved: dict[str, Any], key: str, default: Any) -> Any:
    item = saved.get(key)
    if not isinstance(item, dict):
        return default
    kind = item.get("type")
    if kind == "checkbox":
        return bool(item.get("checked"))
    if kind == "combo":
        data = item.get("data")
        return data if data is not None else item.get("text", default)
    if kind in {"spin", "slider"}:
        return item.get("value", default)
    if kind == "line_edit":
        return item.get("text", default)
    return default


def _target_language_code(label: str) -> str:
    value = label.strip().lower()
    if value in {"vi", "vietnamese"} or "việt" in value or "viet" in value:
        return "vi"
    if value in {"en", "english"} or "english" in value:
        return "en"
    if value in {"ja", "japanese"} or "japan" in value or "nhật" in value:
        return "ja"
    if value in {"ko", "korean"} or "korea" in value or "hàn" in value:
        return "ko"
    if value in {"zh", "chinese"} or "china" in value or "trung" in value:
        return "zh"
    return "vi"
