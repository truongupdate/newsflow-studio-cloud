from __future__ import annotations

import os
from dataclasses import dataclass

STT_PRESET_TINY = "tiny"
STT_PRESET_BASE = "base"
STT_PRESET_SMALL = "small"
STT_PRESET_MEDIUM = "medium"
STT_PRESET_LARGE_V3_TURBO = "large-v3-turbo"
STT_PRESET_DISTIL_LARGE_V3 = "distil-large-v3"
STT_PRESET_LARGE_V3_INT8 = "large-v3-int8"
STT_PRESET_LARGE_V3 = "large-v3"
STT_PRESET_AUTO = "auto_optimized"

DEFAULT_STT_PRESET = STT_PRESET_LARGE_V3_TURBO
SAFE_STT_FALLBACK_PRESET = STT_PRESET_MEDIUM

STT_PRESET_CHOICES: tuple[tuple[str, str], ...] = (
    ("Siêu nhanh - Whisper tiny", STT_PRESET_TINY),
    ("Nhanh ổn định - Whisper base", STT_PRESET_BASE),
    ("Cân bằng - Whisper small", STT_PRESET_SMALL),
    ("Chính xác hơn - Whisper medium", STT_PRESET_MEDIUM),
    ("Nhanh nhưng chuẩn - Whisper large-v3-turbo", STT_PRESET_LARGE_V3_TURBO),
    ("Nhẹ cho tiếng Anh - Distil Whisper large-v3", STT_PRESET_DISTIL_LARGE_V3),
    ("Chuẩn nhất nhưng nhẹ hơn - faster-whisper large-v3 int8", STT_PRESET_LARGE_V3_INT8),
    ("Rất kỹ - Whisper large-v3", STT_PRESET_LARGE_V3),
    ("Tự động tối ưu theo máy", STT_PRESET_AUTO),
)

_CHOICE_VALUES = {value for _label, value in STT_PRESET_CHOICES}
_LIGHT_MODEL_FALLBACKS = {
    STT_PRESET_LARGE_V3: [STT_PRESET_LARGE_V3_TURBO, STT_PRESET_MEDIUM, STT_PRESET_SMALL, STT_PRESET_BASE],
    STT_PRESET_LARGE_V3_TURBO: [STT_PRESET_MEDIUM, STT_PRESET_SMALL, STT_PRESET_BASE],
    STT_PRESET_MEDIUM: [STT_PRESET_SMALL, STT_PRESET_BASE],
    STT_PRESET_SMALL: [STT_PRESET_BASE],
    STT_PRESET_BASE: [],
    STT_PRESET_TINY: [],
}
_ALIASES = {
    "": DEFAULT_STT_PRESET,
    "auto": STT_PRESET_AUTO,
    "auto-optimized": STT_PRESET_AUTO,
    "auto_optimized": STT_PRESET_AUTO,
    "large-v3-int8": STT_PRESET_LARGE_V3_INT8,
    "faster-whisper-large-v3-int8": STT_PRESET_LARGE_V3_INT8,
    "distil-whisper-large-v3": STT_PRESET_DISTIL_LARGE_V3,
    "distil-large-v3": STT_PRESET_DISTIL_LARGE_V3,
    "large-v3-turbo": STT_PRESET_LARGE_V3_TURBO,
    "turbo": STT_PRESET_LARGE_V3_TURBO,
}
_KNOWN_REMOTE_MODELS = {
    STT_PRESET_TINY,
    "tiny.en",
    STT_PRESET_BASE,
    "base.en",
    STT_PRESET_SMALL,
    "small.en",
    STT_PRESET_MEDIUM,
    "medium.en",
    "large",
    "large-v1",
    "large-v2",
    STT_PRESET_LARGE_V3,
    STT_PRESET_LARGE_V3_TURBO,
    "turbo",
    "distil-medium.en",
    "distil-large-v2",
    STT_PRESET_DISTIL_LARGE_V3,
    "distil-large-v3.5",
    "distil-whisper/distil-large-v3",
}


@dataclass(slots=True)
class SttRuntimePlan:
    preset: str
    backend: str
    model: str
    model_candidates: tuple[str, ...]
    compute_types: tuple[str, ...]
    beam_size: int = 5
    temperature: float = 0.0
    vad_filter: bool = True
    word_timestamps: bool = True
    condition_on_previous_text: bool = False
    warning: str = ""

    @property
    def primary_compute_type(self) -> str:
        return self.compute_types[0] if self.compute_types else "int8"


def normalize_stt_preset(value: str | None) -> str:
    raw = str(value or "").strip()
    lowered = raw.casefold()
    if lowered in _ALIASES:
        return _ALIASES[lowered]
    if raw in _CHOICE_VALUES:
        return raw
    return raw or DEFAULT_STT_PRESET


def stt_preset_label(value: str | None) -> str:
    preset = normalize_stt_preset(value)
    for label, data in STT_PRESET_CHOICES:
        if data == preset:
            return label
    return str(value or preset)


def is_known_remote_stt_model(value: str | None) -> bool:
    return str(value or "").strip().casefold() in {item.casefold() for item in _KNOWN_REMOTE_MODELS}


def resolve_stt_runtime_plan(
    preset_value: str | None,
    *,
    language: str | None = None,
    audio_duration_seconds: float | None = None,
    device: str = "auto",
    has_cuda: bool | None = None,
    gpu_vram_gb: float | None = None,
    cpu_count: int | None = None,
) -> SttRuntimePlan:
    preset = normalize_stt_preset(preset_value)
    language_value = str(language or "").strip().casefold()
    chinese_audio = _is_chinese_language(language_value)
    device_value = str(device or "auto").strip().casefold()
    cpu_only = device_value == "cpu"
    cuda_available = False if cpu_only else (_detect_cuda_available() if has_cuda is None else bool(has_cuda))
    vram = _detect_gpu_vram_gb() if gpu_vram_gb is None else float(gpu_vram_gb or 0.0)
    workers = int(cpu_count or os.cpu_count() or 2)
    duration = float(audio_duration_seconds or 0.0)

    compute_types = _compute_types(cuda_available, vram, cpu_only=cpu_only)
    warning = ""
    if preset == STT_PRESET_DISTIL_LARGE_V3:
        if language_value and language_value not in {"en", "english"}:
            warning = "Distil Whisper phù hợp nhất cho tiếng Anh, nên dùng large-v3-turbo cho đa ngôn ngữ."
        return SttRuntimePlan(
            preset=preset,
            backend="faster-whisper",
            model=STT_PRESET_DISTIL_LARGE_V3,
            model_candidates=(
                STT_PRESET_DISTIL_LARGE_V3,
                "distil-whisper/distil-large-v3",
                STT_PRESET_LARGE_V3_TURBO,
                STT_PRESET_MEDIUM,
                STT_PRESET_SMALL,
                STT_PRESET_BASE,
            ),
            compute_types=compute_types,
            warning=warning,
            **_stt_speed_kwargs(
                preset,
                STT_PRESET_DISTIL_LARGE_V3,
                language=language_value,
                duration=duration,
                cuda_available=cuda_available,
            ),
        )
    if preset == STT_PRESET_LARGE_V3_INT8:
        return SttRuntimePlan(
            preset=preset,
            backend="faster-whisper",
            model=STT_PRESET_LARGE_V3,
            model_candidates=tuple(_candidate_chain(STT_PRESET_LARGE_V3, language=language_value)),
            compute_types=compute_types,
            **_stt_speed_kwargs(
                preset, STT_PRESET_LARGE_V3, language=language_value, duration=duration, cuda_available=cuda_available
            ),
        )
    if preset == STT_PRESET_LARGE_V3:
        return SttRuntimePlan(
            preset=preset,
            backend="faster-whisper",
            model=STT_PRESET_LARGE_V3,
            model_candidates=tuple(_candidate_chain(STT_PRESET_LARGE_V3, language=language_value)),
            compute_types=compute_types,
            **_stt_speed_kwargs(
                preset, STT_PRESET_LARGE_V3, language=language_value, duration=duration, cuda_available=cuda_available
            ),
        )
    if preset == STT_PRESET_AUTO:
        if chinese_audio and cuda_available:
            model = STT_PRESET_LARGE_V3
        elif chinese_audio and workers >= 8:
            model = STT_PRESET_LARGE_V3_TURBO
        elif chinese_audio:
            model = STT_PRESET_MEDIUM
        elif cuda_available or workers >= 8:
            model = STT_PRESET_LARGE_V3_TURBO
        else:
            model = STT_PRESET_SMALL if duration >= 600 else STT_PRESET_MEDIUM
        if language_value in {"en", "english"} and _env_flag("AI_VIDEO_FACTORY_STT_LIGHT_ENGLISH", False):
            model = STT_PRESET_DISTIL_LARGE_V3
        return SttRuntimePlan(
            preset=preset,
            backend="faster-whisper",
            model=model,
            model_candidates=tuple(_candidate_chain(model, language=language_value)),
            compute_types=compute_types,
            **_stt_speed_kwargs(
                preset, model, language=language_value, duration=duration, cuda_available=cuda_available
            ),
        )
    if preset == STT_PRESET_LARGE_V3_TURBO:
        return SttRuntimePlan(
            preset=preset,
            backend="faster-whisper",
            model=STT_PRESET_LARGE_V3_TURBO,
            model_candidates=tuple(_candidate_chain(STT_PRESET_LARGE_V3_TURBO, language=language_value)),
            compute_types=compute_types,
            **_stt_speed_kwargs(
                preset,
                STT_PRESET_LARGE_V3_TURBO,
                language=language_value,
                duration=duration,
                cuda_available=cuda_available,
            ),
        )
    if preset in _LIGHT_MODEL_FALLBACKS:
        runtime_model = preset
        if chinese_audio and preset in {
            STT_PRESET_TINY,
            "tiny.en",
            STT_PRESET_BASE,
            "base.en",
        }:
            runtime_model = STT_PRESET_MEDIUM
        return SttRuntimePlan(
            preset=preset,
            backend="faster-whisper",
            model=runtime_model,
            model_candidates=tuple(_candidate_chain(runtime_model, language=language_value)),
            compute_types=compute_types,
            **_stt_speed_kwargs(
                preset, runtime_model, language=language_value, duration=duration, cuda_available=cuda_available
            ),
        )
    return SttRuntimePlan(
        preset=preset,
        backend="faster-whisper",
        model=preset,
        model_candidates=(preset,),
        compute_types=compute_types,
        **_stt_speed_kwargs(preset, preset, language=language_value, duration=duration, cuda_available=cuda_available),
    )


def _stt_speed_kwargs(
    preset: str,
    model: str,
    *,
    language: str | None,
    duration: float,
    cuda_available: bool,
) -> dict[str, object]:
    preset_key = normalize_stt_preset(preset).casefold()
    model_key = normalize_stt_preset(model).casefold()
    long_audio = float(duration or 0.0) >= 180.0
    if _is_chinese_language(language):
        if model_key in {STT_PRESET_MEDIUM, "medium.en"}:
            return {"beam_size": 5, "word_timestamps": not long_audio}
        if model_key in {STT_PRESET_LARGE_V3_TURBO, "turbo"}:
            return {"beam_size": 5, "word_timestamps": not long_audio}
        return {"beam_size": 5}
    if preset_key in {STT_PRESET_LARGE_V3_INT8, STT_PRESET_LARGE_V3}:
        return {}
    if model_key in {STT_PRESET_TINY, "tiny.en", STT_PRESET_BASE, "base.en"}:
        return {"beam_size": 1, "word_timestamps": False}
    if model_key in {STT_PRESET_SMALL, "small.en"}:
        short_audio = float(duration or 0.0) <= 120.0
        return {"beam_size": 1 if long_audio else 3, "word_timestamps": bool(short_audio and not long_audio)}
    if model_key in {STT_PRESET_MEDIUM, "medium.en"}:
        return {"beam_size": 3 if long_audio else 5, "word_timestamps": not long_audio}
    if model_key in {STT_PRESET_LARGE_V3_TURBO, "turbo"} and (long_audio or not cuda_available):
        return {"beam_size": 3, "word_timestamps": not long_audio}
    if preset_key == STT_PRESET_AUTO and long_audio:
        return {"beam_size": 3, "word_timestamps": False}
    return {}


def _candidate_chain(model: str, *, language: str | None = None) -> list[str]:
    root = normalize_stt_preset(model)
    if _is_chinese_language(language):
        if root == STT_PRESET_LARGE_V3:
            return [STT_PRESET_LARGE_V3, STT_PRESET_LARGE_V3_TURBO, STT_PRESET_MEDIUM]
        if root in {STT_PRESET_LARGE_V3_TURBO, "turbo"}:
            return [STT_PRESET_LARGE_V3_TURBO, STT_PRESET_LARGE_V3, STT_PRESET_MEDIUM]
        if root in {STT_PRESET_MEDIUM, "medium.en"}:
            return [STT_PRESET_MEDIUM]
        if root in {
            STT_PRESET_TINY,
            "tiny.en",
            STT_PRESET_BASE,
            "base.en",
        }:
            return [STT_PRESET_MEDIUM]
    candidates = [root]
    for fallback in _LIGHT_MODEL_FALLBACKS.get(root, []):
        if fallback not in candidates:
            candidates.append(fallback)
    return candidates


def _is_chinese_language(language: str | None) -> bool:
    value = str(language or "").strip().casefold()
    return value in {"zh", "zh-cn", "zh-tw", "chinese", "mandarin", "cmn", "cmn-hans", "cmn-hant"}


def _compute_types(has_cuda: bool, gpu_vram_gb: float, *, cpu_only: bool) -> tuple[str, ...]:
    if cpu_only or not has_cuda:
        return ("int8",)
    if gpu_vram_gb and gpu_vram_gb < 6:
        return ("int8", "int8_float16", "float16")
    return ("int8_float16", "float16", "int8")


def _detect_cuda_available() -> bool:
    try:
        import ctranslate2
    except Exception:
        return False
    try:
        return int(ctranslate2.get_cuda_device_count()) > 0
    except Exception:
        return False


def _detect_gpu_vram_gb() -> float:
    try:
        import torch
    except Exception:
        return 0.0
    try:
        if not torch.cuda.is_available():
            return 0.0
        return float(torch.cuda.get_device_properties(0).total_memory) / (1024**3)
    except Exception:
        return 0.0


def _env_flag(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    normalized = value.strip().casefold()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    return default
