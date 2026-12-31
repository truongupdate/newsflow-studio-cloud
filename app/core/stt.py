from __future__ import annotations

import hashlib
import json
import logging
import os
import time
import wave
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from threading import Event, Lock

from app.core.asr_segments import (
    AsrSegmentNormalizationConfig,
    AsrSegmentNormalizationResult,
    AsrSegmentNormalizer,
    save_transcript_segments_result,
)
from app.core.audio import AudioProcessor
from app.core.services.ffmpeg_service import FfmpegService
from app.core.stt_presets import (
    DEFAULT_STT_PRESET,
    SttRuntimePlan,
    is_known_remote_stt_model,
    normalize_stt_preset,
    resolve_stt_runtime_plan,
)
from app.core.subtitle import SubtitleDocument, SubtitleLine

logger = logging.getLogger("ai_video_factory.stt")


_WHISPER_MODEL_CACHE: dict[tuple[object, str, str, str, bool, int], object] = {}
_WHISPER_MODEL_CACHE_LOCK = Lock()


_REMOTE_HEAVY_MODELS = {
    "medium",
    "medium.en",
    "large",
    "large-v1",
    "large-v2",
    "large-v3",
    "large-v3-turbo",
    "turbo",
    "distil-medium.en",
    "distil-large-v2",
    "distil-large-v3",
    "distil-large-v3.5",
}

_REMOTE_LARGE_MODELS = {
    "large",
    "large-v1",
    "large-v2",
    "large-v3",
    "large-v3-turbo",
    "turbo",
    "distil-large-v2",
    "distil-large-v3",
    "distil-large-v3.5",
}


class SpeechToTextService:
    def __init__(self, model_name: str = DEFAULT_STT_PRESET, device: str = "auto"):
        self.requested_model_name = normalize_stt_preset(model_name)
        self.model_name = self.requested_model_name
        self.device = device
        self.last_backend = "faster-whisper"
        self.last_model_used = ""
        self.last_runtime_device = ""
        self.last_compute_type = ""
        self.last_audio_duration_seconds = 0.0
        self.last_process_time_seconds = 0.0
        self.last_segment_count = 0
        self.last_fallback_used = False
        self.last_transcript_segments_result: AsrSegmentNormalizationResult | None = None

    def transcribe(
        self,
        audio_path: str,
        *,
        language: str | None = None,
        transcript_segments_output_path: str | Path | None = None,
        on_log: Callable[[str], None] | None = None,
        on_progress: Callable[[int], None] | None = None,
        cancel_event: Event | None = None,
        pause_event: Event | None = None,
        vad_filter: bool | None = None,
    ) -> SubtitleDocument:
        if not Path(audio_path).exists():
            raise FileNotFoundError(f"Không tìm thấy audio để nhận diện: {audio_path}")
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise RuntimeError("Chưa cài faster-whisper. Hãy cài dependency hoặc dùng chế độ import SRT.") from exc
        _wait_if_paused(pause_event, cancel_event)
        _ensure_device_can_run_model(self.model_name, self.device)
        audio_duration = _audio_duration_seconds(audio_path)
        plan = resolve_stt_runtime_plan(
            self.model_name,
            language=language,
            audio_duration_seconds=audio_duration,
            device=self.device,
            has_cuda=_has_cuda_device() if str(self.device or "auto").strip().casefold() != "cpu" else False,
        )
        if vad_filter is not None:
            plan = replace(plan, vad_filter=bool(vad_filter))
        if plan.warning and on_log:
            on_log(f"[STT] warning={plan.warning}")
        _wait_if_paused(pause_event, cancel_event)
        segments, info = self._run_faster_whisper_with_fallback(
            WhisperModel,
            audio_path,
            language=language,
            plan=plan,
            audio_duration_seconds=audio_duration,
            on_log=on_log,
            on_progress=on_progress,
            cancel_event=cancel_event,
            pause_event=pause_event,
        )
        document = SubtitleDocument(segments, language=language or getattr(info, "language", "und") or "und")
        if transcript_segments_output_path and self.last_transcript_segments_result is not None:
            save_transcript_segments_result(self.last_transcript_segments_result, transcript_segments_output_path)
        return document

    def _run_faster_whisper_with_fallback(
        self,
        model_cls,
        audio_path: str,
        *,
        language: str | None,
        plan: SttRuntimePlan,
        audio_duration_seconds: float,
        on_log: Callable[[str], None] | None,
        on_progress: Callable[[int], None] | None,
        cancel_event: Event | None,
        pause_event: Event | None,
    ):
        last_error: Exception | None = None
        attempted: list[str] = []
        start_time = time.monotonic()
        original_request = self.requested_model_name
        self.last_audio_duration_seconds = max(0.0, float(audio_duration_seconds or 0.0))
        self.last_process_time_seconds = 0.0
        self.last_segment_count = 0
        self.last_fallback_used = False

        for model_index, runtime_model_name in enumerate(plan.model_candidates):
            model_error_count = 0
            skip_remaining_cuda = False
            local_files_only = _requires_preloaded_model(runtime_model_name)
            if local_files_only:
                try:
                    _ensure_preloaded_model(runtime_model_name)
                except Exception as exc:
                    last_error = exc
                    attempted.append(f"{runtime_model_name}:preload={exc}")
                    continue
            for runtime_device, compute_type in _runtime_candidates(self.device, plan=plan):
                if skip_remaining_cuda and runtime_device == "cuda":
                    continue
                self.model_name = runtime_model_name
                cpu_threads = max(1, (os.cpu_count() or 2) - 1) if runtime_device == "cpu" else 0
                model_source, resolved_from_cache = _resolve_cached_whisper_model_source(
                    runtime_model_name,
                    local_files_only=local_files_only,
                )
                if on_log:
                    if resolved_from_cache:
                        on_log(f"STT: dùng model Whisper cache local/offline: {self.model_name}.")
                    else:
                        on_log(f"STT: nạp model Whisper {self.model_name}; nếu chưa có cache sẽ tải lần đầu.")
                    on_log(
                        f"[STT] backend={plan.backend} model={runtime_model_name} compute={compute_type} "
                        f"language={language or 'auto'} beam={plan.beam_size} vad={str(plan.vad_filter).lower()}"
                    )
                model_kwargs: dict[str, object] = {
                    "device": runtime_device,
                    "compute_type": compute_type,
                    "local_files_only": local_files_only or resolved_from_cache,
                    "num_workers": 1,
                }
                if runtime_device == "cpu":
                    model_kwargs["cpu_threads"] = cpu_threads
                logger.info(
                    "Start faster-whisper model=%s device=%s compute_type=%s cpu_threads=%s audio=%s",
                    self.model_name,
                    runtime_device,
                    compute_type,
                    cpu_threads,
                    audio_path,
                )
                try:
                    model = _get_cached_whisper_model(
                        model_cls,
                        model_source,
                        runtime_device=runtime_device,
                        compute_type=compute_type,
                        local_files_only=local_files_only or resolved_from_cache,
                        cpu_threads=cpu_threads,
                        model_kwargs=model_kwargs,
                    )
                    self.last_model_used = runtime_model_name
                    self.last_runtime_device = runtime_device
                    self.last_compute_type = compute_type
                    _wait_if_paused(pause_event, cancel_event)
                    segments_iter, info = model.transcribe(
                        audio_path,
                        language=language,
                        **_transcription_options(runtime_model_name, language, plan=plan),
                    )
                    raw_segments = []
                    total_duration = max(
                        float(getattr(info, "duration", 0.0) or 0.0),
                        self.last_audio_duration_seconds,
                        0.1,
                    )
                    self.last_audio_duration_seconds = total_duration
                    for segment in segments_iter:
                        _wait_if_paused(pause_event, cancel_event)
                        raw_segments.append(segment)
                        if on_progress:
                            on_progress(min(99, int((float(segment.end) / total_duration) * 100)))
                    detected = language or getattr(info, "language", "und") or "und"
                    normalization = AsrSegmentNormalizer(
                        AsrSegmentNormalizationConfig(min_duration=0.3, short_duration=0.6, merge_max_gap=0.35)
                    ).normalize(
                        raw_segments,
                        language=detected,
                        on_log=lambda message: logger.info(message),
                    )
                    self.last_transcript_segments_result = normalization
                    lines = [
                        SubtitleLine(
                            index=index,
                            start_ms=int(round(item.start_time * 1000)),
                            end_ms=int(round(item.end_time * 1000)),
                            text=item.original_text,
                        )
                        for index, item in enumerate(normalization.segments, start=1)
                    ]
                    if on_progress:
                        on_progress(100)
                    self.last_segment_count = len(lines)
                    self.last_process_time_seconds = max(0.0, time.monotonic() - start_time)
                    self.last_fallback_used = (
                        runtime_model_name != original_request
                        or runtime_device != _primary_runtime_device(self.device, plan)
                        or compute_type != plan.primary_compute_type
                    )
                    logger.info(
                        "faster-whisper done model=%s runtime_device=%s compute_type=%s segments=%s",
                        self.model_name,
                        self.last_runtime_device,
                        self.last_compute_type,
                        len(lines),
                    )
                    if on_log:
                        on_log(
                            f"[STT] audio_duration={self.last_audio_duration_seconds:.1f}s "
                            f"process_time={self.last_process_time_seconds:.1f}s segments={self.last_segment_count}"
                        )
                        on_log(f"[STT] fallback={str(self.last_fallback_used).lower()}")
                    return lines, info
                except Exception as exc:
                    last_error = exc
                    model_error_count += 1
                    attempted.append(f"{runtime_model_name}:{runtime_device}/{compute_type}={exc}")
                    _discard_cached_whisper_model(
                        model_cls,
                        model_source,
                        runtime_device=runtime_device,
                        compute_type=compute_type,
                        local_files_only=local_files_only or resolved_from_cache,
                        cpu_threads=cpu_threads,
                    )
                    logger.warning(
                        "faster-whisper failed, trying next STT fallback. model=%s device=%s compute=%s error=%s",
                        runtime_model_name,
                        runtime_device,
                        compute_type,
                        exc,
                    )
                    if on_log:
                        on_log(f"[STT] error model={runtime_model_name} compute={compute_type}: {exc}")
                    if runtime_device == "cuda":
                        skip_remaining_cuda = True
                    if model_error_count >= 2 and runtime_device != "cuda":
                        break
            if model_index < len(plan.model_candidates) - 1:
                self.last_fallback_used = True
                if on_log:
                    on_log(f"[STT] fallback model {runtime_model_name} -> {plan.model_candidates[model_index + 1]}")
        if last_error:
            raise RuntimeError(
                "Không chạy được faster-whisper sau khi thử fallback STT: " + "; ".join(attempted[-6:])
            ) from last_error
        raise RuntimeError("Không chạy được faster-whisper")

    def transcribe_video(
        self,
        video_path: str,
        temp_audio_path: str,
        *,
        ffmpeg_path: str = "ffmpeg",
        ffprobe_path: str | None = None,
        cache_dir: str | None = None,
        reuse_audio_cache: bool = True,
        language: str | None = None,
        transcript_segments_output_path: str | Path | None = None,
        on_log: Callable[[str], None] | None = None,
        on_progress: Callable[[int], None] | None = None,
        cancel_event: Event | None = None,
        pause_event: Event | None = None,
        vad_filter: bool | None = None,
    ) -> SubtitleDocument:
        FfmpegService(ffmpeg_path, ffprobe_path or _ffprobe_for_ffmpeg(ffmpeg_path)).probe_video(
            video_path, require_audio=True
        )
        signature = _video_signature(video_path, cancel_event=cancel_event)
        audio_path = _cached_audio_path(video_path, temp_audio_path, cache_dir=cache_dir, signature=signature)
        manifest_path = audio_path.with_suffix(".json")
        if reuse_audio_cache and _valid_audio_cache(audio_path, manifest_path, video_path, signature):
            if on_log:
                on_log(f"STT: dùng cache audio 16 kHz mono: {audio_path}")
        else:
            if on_log:
                on_log("STT: trích audio 16 kHz mono từ video bằng FFmpeg.")
            AudioProcessor(ffmpeg_path).extract_audio(
                video_path, str(audio_path), cancel_event=cancel_event, on_log=on_log
            )
            _write_audio_cache_manifest(manifest_path, video_path, signature)
            if on_log:
                on_log(f"STT: đã lưu cache audio 16 kHz mono: {audio_path}")
        if on_progress:
            on_progress(15)
        if on_log:
            on_log(f"STT: nhận diện transcript bằng faster-whisper model {self.model_name}.")
        return self.transcribe(
            str(audio_path),
            language=language,
            transcript_segments_output_path=transcript_segments_output_path,
            on_log=on_log,
            cancel_event=cancel_event,
            pause_event=pause_event,
            vad_filter=vad_filter,
            on_progress=lambda value: on_progress(15 + int(max(0, min(100, value)) * 0.85)) if on_progress else None,
        )


def _wait_if_paused(pause_event: Event | None, cancel_event: Event | None) -> None:
    while pause_event and pause_event.is_set():
        if cancel_event and cancel_event.is_set():
            raise RuntimeError("Đã dừng STT theo yêu cầu.")
        time.sleep(0.2)
    if cancel_event and cancel_event.is_set():
        raise RuntimeError("Đã dừng STT theo yêu cầu.")


def _whisper_model_cache_key(
    model_cls,
    model_name: str,
    *,
    runtime_device: str,
    compute_type: str,
    local_files_only: bool,
    cpu_threads: int,
) -> tuple[object, str, str, str, bool, int]:
    return (
        model_cls,
        str(model_name or "").strip(),
        str(runtime_device or "").strip(),
        str(compute_type or "").strip(),
        bool(local_files_only),
        int(cpu_threads or 0),
    )


def _get_cached_whisper_model(
    model_cls,
    model_name: str,
    *,
    runtime_device: str,
    compute_type: str,
    local_files_only: bool,
    cpu_threads: int,
    model_kwargs: dict[str, object],
):
    key = _whisper_model_cache_key(
        model_cls,
        model_name,
        runtime_device=runtime_device,
        compute_type=compute_type,
        local_files_only=local_files_only,
        cpu_threads=cpu_threads,
    )
    with _WHISPER_MODEL_CACHE_LOCK:
        cached = _WHISPER_MODEL_CACHE.get(key)
    if cached is not None:
        logger.info(
            "Reuse cached faster-whisper model=%s device=%s compute_type=%s",
            model_name,
            runtime_device,
            compute_type,
        )
        return cached

    loaded = model_cls(model_name, **model_kwargs)
    with _WHISPER_MODEL_CACHE_LOCK:
        return _WHISPER_MODEL_CACHE.setdefault(key, loaded)


def _resolve_cached_whisper_model_source(model_name: str, *, local_files_only: bool) -> tuple[str, bool]:
    value = str(model_name or "").strip()
    if not value:
        return value, False
    if Path(value).expanduser().exists():
        return value, True
    try:
        from faster_whisper.utils import download_model
    except Exception:
        return value, bool(local_files_only)
    try:
        return str(download_model(value, local_files_only=True)), True
    except Exception:
        return value, bool(local_files_only)


def _discard_cached_whisper_model(
    model_cls,
    model_name: str,
    *,
    runtime_device: str,
    compute_type: str,
    local_files_only: bool,
    cpu_threads: int,
) -> None:
    key = _whisper_model_cache_key(
        model_cls,
        model_name,
        runtime_device=runtime_device,
        compute_type=compute_type,
        local_files_only=local_files_only,
        cpu_threads=cpu_threads,
    )
    with _WHISPER_MODEL_CACHE_LOCK:
        _WHISPER_MODEL_CACHE.pop(key, None)


def _cached_audio_path(video_path: str, temp_audio_path: str, *, cache_dir: str | None, signature: str) -> Path:
    root = Path(cache_dir).expanduser() if cache_dir else Path(temp_audio_path).expanduser().parent / "stt_audio_cache"
    root.mkdir(parents=True, exist_ok=True)
    source_name = Path(video_path).stem or "video"
    safe_name = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in source_name)[:48]
    return root / f"{safe_name}_{signature}_16k_mono.wav"


def _video_signature(video_path: str, *, cancel_event: Event | None = None) -> str:
    digest = hashlib.sha256()
    with Path(video_path).expanduser().open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("Đã dừng STT theo yêu cầu.")
            digest.update(chunk)
    return digest.hexdigest()[:16]


def _valid_audio_cache(audio_path: Path, manifest_path: Path, video_path: str, signature: str) -> bool:
    if not audio_path.exists() or audio_path.stat().st_size <= 44:
        return False
    if not manifest_path.exists():
        return False
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    source = Path(video_path).expanduser()
    return (
        manifest.get("source_hash") == signature
        and manifest.get("source_size") == source.stat().st_size
        and manifest.get("sample_rate") == 16000
        and manifest.get("channels") == 1
        and manifest.get("format") == "pcm_s16le_wav"
    )


def _write_audio_cache_manifest(manifest_path: Path, video_path: str, signature: str) -> None:
    source = Path(video_path).expanduser()
    payload = {
        "source_path": str(source),
        "source_hash": signature,
        "source_size": source.stat().st_size,
        "sample_rate": 16000,
        "channels": 1,
        "format": "pcm_s16le_wav",
    }
    manifest_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _ffprobe_for_ffmpeg(ffmpeg_path: str) -> str:
    path = Path(ffmpeg_path)
    if path.name.lower().startswith("ffmpeg") and path.parent != Path("."):
        suffix = path.suffix or ".exe"
        return str(path.with_name(f"ffprobe{suffix}"))
    return "ffprobe"


def _transcription_options(
    model_name: str, language: str | None, *, plan: SttRuntimePlan | None = None
) -> dict[str, object]:
    language_key = str(language or "").strip().casefold()
    chinese_audio = language_key in {"zh", "zh-cn", "zh-tw", "chinese", "mandarin", "cmn", "cmn-hans", "cmn-hant"}
    beam_size = int(getattr(plan, "beam_size", 5) or 5)
    if chinese_audio:
        beam_size = 5
    vad_filter = bool(getattr(plan, "vad_filter", True))
    word_timestamps = bool(getattr(plan, "word_timestamps", True))
    options: dict[str, object] = {
        "vad_filter": vad_filter,
        "vad_parameters": {
            "min_silence_duration_ms": 500,
            "speech_pad_ms": 300,
        },
        "beam_size": beam_size,
        "best_of": beam_size,
        "condition_on_previous_text": bool(getattr(plan, "condition_on_previous_text", False)),
        "word_timestamps": word_timestamps,
        "temperature": float(getattr(plan, "temperature", 0.0) or 0.0),
        "task": "transcribe",
        "compression_ratio_threshold": 2.4,
        "log_prob_threshold": -1.0,
        "no_speech_threshold": 0.6 if chinese_audio else 0.55,
    }
    options.update(_transcription_hints(language))
    return options


def _transcription_hints(language: str | None) -> dict[str, str]:
    value = str(language or "").strip().casefold()
    if value in {"zh", "zh-cn", "zh-tw", "chinese", "mandarin"}:
        return {"initial_prompt": "以下是普通话中文对白。请使用简体中文汉字转写，不要写拼音。"}
    return {}


def _requires_preloaded_model(model_name: str) -> bool:
    value = str(model_name or "").strip()
    if not value:
        return False
    if Path(value).expanduser().exists():
        return False
    if is_known_remote_stt_model(value):
        return False
    return "/" in value


def _ensure_preloaded_model(model_name: str) -> None:
    try:
        from faster_whisper.utils import download_model
    except ImportError as exc:
        raise RuntimeError("Chua cai faster-whisper de kiem tra model STT.") from exc
    try:
        download_model(model_name, local_files_only=True)
    except Exception as exc:
        raise RuntimeError(
            f"Whisper model {model_name} chua co san trong cache. "
            "Workflow khong tu tai model STT lon vi buoc tai/load co the keo dai va kho dung ngay. "
            "Hay chon Whisper base/small de chay nhanh, hoac tai model nay truoc roi chay lai."
        ) from exc


def _ensure_device_can_run_model(model_name: str, device: str) -> None:
    del model_name, device
    return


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


def _primary_runtime_device(device: str, plan: SttRuntimePlan | None = None) -> str:
    candidates = _runtime_candidates(device, plan=plan)
    return candidates[0][0] if candidates else "cpu"


def _audio_duration_seconds(audio_path: str | Path) -> float:
    path = Path(audio_path)
    if not path.exists() or path.suffix.casefold() != ".wav":
        return 0.0
    try:
        with wave.open(str(path), "rb") as handle:
            frames = handle.getnframes()
            rate = handle.getframerate()
            if rate <= 0:
                return 0.0
            return max(0.0, float(frames) / float(rate))
    except Exception:
        return 0.0
