from __future__ import annotations

import logging
import os
from abc import ABC, abstractmethod
from collections.abc import Callable
from pathlib import Path

from app.core.asr_segments import AsrSegmentNormalizationConfig, AsrSegmentNormalizer
from app.core.models.errors import AppError, ProviderError
from app.core.models.subtitle import SubtitleSegment, SubtitleTrack
from app.core.stt_presets import DEFAULT_STT_PRESET, SttRuntimePlan, normalize_stt_preset, resolve_stt_runtime_plan

logger = logging.getLogger(__name__)


class AsrService(ABC):
    @abstractmethod
    def transcribe(
        self,
        audio_path: str,
        *,
        language: str | None = None,
        duration_seconds: float | None = None,
        on_progress: Callable[[int], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> SubtitleTrack:
        raise NotImplementedError


class FasterWhisperAsrService(AsrService):
    def __init__(self, model_name: str = DEFAULT_STT_PRESET, device: str = "auto"):
        self.requested_model_name = normalize_stt_preset(model_name)
        self.model_name = self.requested_model_name
        self.device = device
        self._model = None
        self._runtime_device = ""
        self._runtime_compute_type = ""
        self._force_cpu = False
        self._runtime_plan: SttRuntimePlan | None = None

    def _load_model(self, plan: SttRuntimePlan):
        if self._model is not None:
            return self._model
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise ProviderError("Chưa cài faster-whisper") from exc
        errors: list[str] = []
        skip_remaining_cuda = False
        for device, compute_type in _runtime_candidates(self.device, plan=plan, force_cpu=self._force_cpu):
            if skip_remaining_cuda and device == "cuda":
                continue
            cpu_threads = max(1, (os.cpu_count() or 2) - 1) if device == "cpu" else 0
            logger.info(
                "Đang nạp model ASR %s trên %s, compute_type=%s, cpu_threads=%s",
                self.model_name,
                device,
                compute_type,
                cpu_threads,
            )
            try:
                model_source, resolved_from_cache = _resolve_cached_whisper_model_source(self.model_name)
                if resolved_from_cache:
                    logger.info("ASR using local cached Whisper model: %s -> %s", self.model_name, model_source)
                self._model = WhisperModel(
                    model_source,
                    device=device,
                    compute_type=compute_type,
                    cpu_threads=cpu_threads,
                    local_files_only=resolved_from_cache,
                    num_workers=1,
                )
            except Exception as exc:
                errors.append(f"{device}/{compute_type}: {exc}")
                if device == "cuda":
                    logger.warning("ASR CUDA load failed, fallback CPU/int8. model=%s error=%s", self.model_name, exc)
                    self._force_cpu = True
                    skip_remaining_cuda = True
                    continue
                raise ProviderError(f"Không nạp được model ASR {self.model_name}: {exc}") from exc
            self._runtime_device = device
            self._runtime_compute_type = compute_type
            logger.info(
                "ASR model loaded: model=%s runtime_device=%s compute_type=%s",
                self.model_name,
                self._runtime_device,
                self._runtime_compute_type,
            )
            return self._model
        raise ProviderError(f"Không nạp được model ASR {self.model_name}: {'; '.join(errors)}")

    def transcribe(
        self,
        audio_path: str,
        *,
        language: str | None = None,
        duration_seconds: float | None = None,
        on_progress: Callable[[int], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> SubtitleTrack:
        audio_file = Path(audio_path)
        if not audio_file.exists():
            raise ProviderError(f"File âm thanh không tồn tại: {audio_path}")
        if audio_file.stat().st_size <= 44:
            raise ProviderError(f"File âm thanh STT rỗng hoặc không hợp lệ: {audio_path}")
        if should_cancel and should_cancel():
            raise AppError("Đã dừng nhận diện lời nói")
        logger.info(
            "ASR input audio=%s size=%s duration_hint=%s", audio_path, audio_file.stat().st_size, duration_seconds
        )
        plan = resolve_stt_runtime_plan(
            self.requested_model_name,
            language=language,
            audio_duration_seconds=duration_seconds,
            device=self.device,
            has_cuda=_has_cuda_device() if str(self.device or "auto").strip().casefold() != "cpu" else False,
        )
        self._runtime_plan = plan
        self.model_name = plan.model
        try:
            segments, info, normalization = self._transcribe_with_loaded_model(
                audio_path,
                language=language,
                duration_seconds=duration_seconds,
                on_progress=on_progress,
                should_cancel=should_cancel,
            )
        except AppError:
            raise
        except Exception as exc:
            if self._runtime_device != "cuda":
                raise ProviderError(f"ASR lỗi khi nhận diện: {exc}") from exc
            logger.warning("ASR CUDA transcribe failed, retry CPU/int8. model=%s error=%s", self.model_name, exc)
            self._model = None
            self._force_cpu = True
            segments, info, normalization = self._transcribe_with_loaded_model(
                audio_path,
                language=language,
                duration_seconds=duration_seconds,
                on_progress=on_progress,
                should_cancel=should_cancel,
            )
        if on_progress:
            on_progress(100)
        detected = getattr(info, "language", None) or language or "und"
        return SubtitleTrack(
            language=detected,
            name="Nhận diện lời nói",
            segments=segments,
            style={
                "asr_normalization": {
                    "source_segment_count": normalization.source_segment_count,
                    "segment_count": normalization.segment_count,
                    "removed_count": normalization.removed_count,
                    "merged_count": normalization.merged_count,
                    "split_count": normalization.split_count,
                    "low_confidence_count": normalization.low_confidence_count,
                    "total_speech_duration": round(normalization.total_speech_duration, 3),
                }
            },
        )

    def _transcribe_with_loaded_model(
        self,
        audio_path: str,
        *,
        language: str | None,
        duration_seconds: float | None,
        on_progress: Callable[[int], None] | None,
        should_cancel: Callable[[], bool] | None,
    ):
        model = self._load_model(
            self._runtime_plan or resolve_stt_runtime_plan(self.model_name, language=language, device=self.device)
        )
        logger.info(
            "ASR transcribe start: model=%s runtime_device=%s compute_type=%s",
            self.model_name,
            self._runtime_device,
            self._runtime_compute_type,
        )
        segments_iter, info = model.transcribe(
            audio_path,
            language=language or None,
            **_transcription_options(self.model_name, language, plan=self._runtime_plan),
        )
        raw_segments = []
        last_progress = 0
        for segment in segments_iter:
            if should_cancel and should_cancel():
                raise AppError("Đã dừng nhận diện lời nói")
            raw_segments.append(segment)
            if duration_seconds and duration_seconds > 0 and on_progress:
                progress = min(99, max(last_progress, int((segment.end / duration_seconds) * 100)))
                if progress > last_progress:
                    last_progress = progress
                    on_progress(progress)
        detected = getattr(info, "language", None) or language or "und"
        normalization = AsrSegmentNormalizer(
            AsrSegmentNormalizationConfig(min_duration=0.3, short_duration=0.6, merge_max_gap=0.35)
        ).normalize(
            raw_segments,
            language=detected,
            on_log=lambda message: logger.info(message),
        )
        segments = [
            SubtitleSegment(
                start_ms=int(round(item.start_time * 1000)),
                end_ms=int(round(item.end_time * 1000)),
                text=item.original_text,
            )
            for item in normalization.segments
        ]
        return segments, info, normalization


def _transcription_options(
    model_name: str, language: str | None, *, plan: SttRuntimePlan | None = None
) -> dict[str, object]:
    beam_size = int(getattr(plan, "beam_size", 5) or 5)
    options: dict[str, object] = {
        "vad_filter": True,
        "vad_parameters": {
            "min_silence_duration_ms": 500,
            "speech_pad_ms": 300,
        },
        "beam_size": beam_size,
        "best_of": beam_size,
        "condition_on_previous_text": False,
        "word_timestamps": True,
        "temperature": 0.0,
        "task": "transcribe",
        "compression_ratio_threshold": 2.4,
        "log_prob_threshold": -1.0,
        "no_speech_threshold": 0.55,
    }
    options.update(_transcription_hints(language))
    return options


def _transcription_hints(language: str | None) -> dict[str, str]:
    value = str(language or "").strip().casefold()
    if value in {"zh", "zh-cn", "zh-tw", "chinese", "mandarin"}:
        return {"initial_prompt": "以下是普通话中文对白。请使用简体中文汉字转写，不要写拼音。"}
    return {}


def _runtime_candidates(
    device: str, *, plan: SttRuntimePlan | None = None, force_cpu: bool = False
) -> list[tuple[str, str]]:
    compute_types = tuple(getattr(plan, "compute_types", ()) or ())
    if not compute_types:
        compute_types = ("int8_float16", "float16")
    if force_cpu:
        return [("cpu", "int8")]
    value = str(device or "auto").strip().casefold()
    if value == "cpu":
        return [("cpu", "int8")]
    if value == "cuda":
        return _dedupe_runtime_candidates([("cuda", item) for item in compute_types] + [("cpu", "int8")])
    if _has_cuda_device():
        return _dedupe_runtime_candidates([("cuda", item) for item in compute_types] + [("cpu", "int8")])
    return [("cpu", "int8")]


def _resolve_cached_whisper_model_source(model_name: str) -> tuple[str, bool]:
    value = str(model_name or "").strip()
    if not value:
        return value, False
    if Path(value).expanduser().exists():
        return value, True
    try:
        from faster_whisper.utils import download_model
    except Exception:
        return value, False
    try:
        return str(download_model(value, local_files_only=True)), True
    except Exception:
        return value, False


def _has_cuda_device() -> bool:
    try:
        import ctranslate2
    except Exception:
        return False
    try:
        return int(ctranslate2.get_cuda_device_count()) > 0
    except Exception:
        return False


def _dedupe_runtime_candidates(candidates: list[tuple[str, str]]) -> list[tuple[str, str]]:
    result: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for runtime_device, compute_type in candidates:
        key = (str(runtime_device or "").strip(), str(compute_type or "").strip())
        if not key[0] or not key[1] or key in seen:
            continue
        seen.add(key)
        result.append(key)
    return result
