from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from importlib.util import find_spec
from pathlib import Path
from threading import Event, RLock
from time import monotonic, sleep
from typing import Any

from app.config.secrets import get_env_secret
from app.config.settings import AppSettings
from app.core.asr_segments import save_track_as_transcript_segments
from app.core.cache_manager import fast_file_signature, file_sha1, write_json
from app.core.final_sync_renderer import FinalSyncCheckOptions, FinalSyncRenderer
from app.core.models.errors import AppError, OperationCancelledError, ValidationError, hint_for_error
from app.core.models.project import Project
from app.core.models.render import AudioMixConfig, RenderConfig
from app.core.models.subtitle import SubtitleTrack
from app.core.pipelines.tts_pipeline import TtsPipeline
from app.core.render.ffmpeg_builder import FfmpegCommandBuilder, format_command, resolve_canvas_size
from app.core.render.render_pipeline import RenderPipeline, RenderResult
from app.core.renderer import parse_ffmpeg_speed, parse_ffmpeg_time_seconds, render_progress_percent
from app.core.services.asr_service import AsrService, FasterWhisperAsrService
from app.core.services.ffmpeg_service import FfmpegService
from app.core.services.process_control import cleanup_partial_file
from app.core.services.subtitle_service import SubtitleService
from app.core.services.translation_service import (
    GROQ_API_KEY_ENV,
    KROUTER_API_KEY_ENV,
    AiTranslationConfig,
    TranslationService,
    make_translation_service,
)
from app.core.services.tts_provider_system import canonical_provider_id, make_tts_runtime_provider
from app.core.services.tts_service import TtsService, make_tts_service
from app.core.stt_presets import DEFAULT_STT_PRESET
from app.core.target_subtitle_generator import TargetSubtitleGenerator, TargetSubtitleOptions
from app.core.translated_segments import (
    TranslationTimingConfig,
    save_translated_track_as_segments,
    translated_segments_to_subtitle_track,
)
from app.core.video_text_processing_pipeline import VideoTextProcessingOptions, VideoTextProcessingPipeline

logger = logging.getLogger(__name__)


def _utc_now_iso() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat()

AutoEventCallback = Callable[[dict[str, Any]], None]
LogCallback = Callable[[str], None]


PIPELINE_STEPS: tuple[tuple[str, str], ...] = (
    ("prepare", "Chuẩn bị"),
    ("transcribe", "Nhận diện"),
    ("translate", "Dịch"),
    ("tts", "TTS"),
    ("audio", "Ghép audio"),
    ("mask", "Xử lý subtitle cũ"),
    ("subtitle", "Render subtitle mới"),
    ("export", "Xuất video"),
    ("done", "Hoàn tất"),
)

# Trọng số chi phí thời gian tương đối của từng bước, dùng làm mồi cho ETA khi
# chưa có số đo thực tế. Khi đã có bước chạy xong, ETA tự hiệu chỉnh theo thời
# gian thực thay vì giả định tuyến tính theo phần trăm.
DEFAULT_STEP_WEIGHTS: dict[str, float] = {
    "prepare": 1.0,
    "transcribe": 6.0,
    "translate": 3.0,
    "tts": 6.0,
    "audio": 2.0,
    "mask": 3.0,
    "subtitle": 1.0,
    "export": 8.0,
    "done": 0.0,
}

# Các giai đoạn có cache: dùng cho tóm tắt metrics và log có cấu trúc.
CACHE_STAGES: tuple[str, ...] = ("asr", "translate", "tts", "audio", "render")


@dataclass(slots=True)
class AutoPipelineOptions:
    mode: str = "auto_full"
    run_asr: bool = True
    run_translation: bool = True
    run_tts: bool = True
    process_original_audio: bool = True
    mask_old_subtitles: bool = False
    burn_new_subtitles: bool = True
    export_video: bool = True
    reuse_cache: bool = True
    asr_language: str | None = None
    source_language: str | None = None
    target_language: str = "vi"
    voice: str = "vi-VN-NamMinhNeural"
    tts_rate: str = "+12%"
    tts_pitch: str = "+4Hz"
    tts_parallelism: int = 2
    tts_batch_lines: int = 4


@dataclass(slots=True)
class AutoPipelineResult:
    project: Project
    output_path: str = ""
    subtitle_path: str = ""
    subtitle_srt_path: str = ""
    subtitle_vtt_path: str = ""
    bilingual_json_path: str = ""
    dub_path: str = ""
    job_dir: str = ""
    logs: list[str] = field(default_factory=list)
    steps: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Tóm tắt máy-đọc-được về hiệu năng/cache; cũng được ghi ra metrics.json.
    metrics: dict[str, Any] = field(default_factory=dict)
    metrics_path: str = ""


class AutoPipelineService:
    def __init__(
        self,
        settings: AppSettings,
        ffmpeg: FfmpegService,
        builder: FfmpegCommandBuilder,
        render_pipeline: RenderPipeline,
        *,
        subtitle_service: SubtitleService | None = None,
        translation_factory: Callable[..., TranslationService] = make_translation_service,
        tts_factory: Callable[[str], TtsService] = make_tts_service,
        asr_factory: Callable[[str, str], AsrService] | None = None,
    ):
        self.settings = settings
        self.ffmpeg = ffmpeg
        self.builder = builder
        self.render_pipeline = render_pipeline
        self.subtitle_service = subtitle_service or SubtitleService()
        self.translation_factory = translation_factory
        self.tts_factory = tts_factory
        self.asr_factory = asr_factory or (lambda model_name, device: FasterWhisperAsrService(model_name, device))
        self.cancel_event: Event | None = None
        self.pause_event: Event | None = None
        self.on_event: AutoEventCallback | None = None
        self.on_log: LogCallback | None = None
        self.started_at = 0.0
        self.logs: list[str] = []
        self.step_states: dict[str, dict[str, Any]] = {}
        self.current_step = ""
        self.current_project: Project | None = None
        self.current_options: AutoPipelineOptions | None = None
        self._state_lock = RLock()
        self.job_dir = Path(self.settings.cache_dir) / "auto_pipeline"
        self.video_cache_dir = self.job_dir
        self.video_signature = ""
        # Quan sát hiệu năng: cache hit/miss theo giai đoạn và encoder render thực tế.
        self.cache_status: dict[str, str] = {}
        self.render_encoder = ""
        self.input_size_bytes = 0
        self.output_size_bytes = 0

    def run_full_auto_pipeline(
        self,
        project_config: Project,
        options: AutoPipelineOptions,
        *,
        on_event: AutoEventCallback | None = None,
        on_log: LogCallback | None = None,
        cancel_event: Event | None = None,
        pause_event: Event | None = None,
    ) -> AutoPipelineResult:
        self.cancel_event = cancel_event or Event()
        self.pause_event = pause_event
        self.on_event = on_event
        self.on_log = on_log
        self.current_project = project_config
        self.current_options = options
        self.started_at = monotonic()
        self.logs = []
        self.cache_status = {}
        self.render_encoder = ""
        self.input_size_bytes = 0
        self.output_size_bytes = 0
        self.step_states = {
            key: {
                "label": label,
                "status": "pending",
                "progress": 0,
                "detail": "",
                "started_at": None,
                "ended_at": None,
                "duration_seconds": None,
            }
            for key, label in PIPELINE_STEPS
        }
        self._emit_event("start", "prepare", "Bắt đầu pipeline tự động", 0)

        project = project_config
        result = AutoPipelineResult(project=project)

        try:
            self._run_step("prepare", lambda: self.validate_inputs(project, options))
            if options.reuse_cache:
                self._restore_from_resume_checkpoint(project, options)

            if self._needs_original_track(options):
                original = project.subtitles.get("original")
                if options.run_asr or not (original and original.segments):
                    self._run_step("transcribe", lambda: self.transcribe_speech(project, options))
                else:
                    self._skip_step("transcribe", "Đã có phụ đề gốc và mục nhận diện đang tắt")
            else:
                self._skip_step("transcribe", "Chế độ hiện tại không cần nhận diện")

            if self._needs_translation(options):
                translated = project.subtitles.get("translated")
                if options.run_translation or not (translated and translated.segments):
                    self._run_step("translate", lambda: self.translate_segments(project, options))
                else:
                    self._skip_step("translate", "Đã có bản dịch và mục dịch đang tắt")
            else:
                self._skip_step("translate", "Chế độ hiện tại không cần dịch")

            self._run_audio_and_mask_stage(project, options)

            if self._needs_subtitle_asset(options):
                subtitle_paths = (
                    self._run_step(
                        "subtitle",
                        lambda: self.build_vietnamese_subtitle(project, options),
                    )
                    or {}
                )
                result.subtitle_path = str(subtitle_paths.get("ass") or "")
                result.subtitle_srt_path = str(subtitle_paths.get("srt") or "")
                result.subtitle_vtt_path = str(subtitle_paths.get("vtt") or "")
                result.bilingual_json_path = str(subtitle_paths.get("json") or "")
            else:
                self._skip_step("subtitle", "Không bật đè phụ đề mới")

            if self._needs_export(options):
                render_result = self._run_step("export", lambda: self.render_final_video(project, options))
                result.output_path = str(render_result.output_path if render_result else "")
            else:
                self._skip_step("export", "Chế độ hiện tại không xuất video cuối")

            self._complete_step("done", "Pipeline tự động hoàn tất")
            result.project = project
            result.dub_path = project.audio_mix.dub_path
            result.job_dir = str(self.video_cache_dir)
            result.logs = list(self.logs)
            result.steps = self._copy_step_states()
            self._write_resume_checkpoint("done")
            self._finalize_metrics(result, project, "done")
            return result
        except Exception as exc:
            if self.current_step and self.step_states.get(self.current_step, {}).get("status") == "running":
                self._fail_step(self.current_step, str(exc))
            self._emit_log(f"[auto] failed step={self.current_step or '?'} error={exc}")
            self._write_resume_checkpoint("failed", error=str(exc))
            cancelled = isinstance(exc, AppError) and "hủy" in str(exc).lower()
            self._finalize_metrics(
                result,
                project,
                "cancel" if cancelled else "failed",
                error=str(exc),
            )
            raise

    def validate_inputs(self, project: Project, options: AutoPipelineOptions) -> str:
        self._check_cancel()
        source = Path(project.source_video or "")
        if not project.source_video or not source.exists():
            raise ValidationError("Hãy chọn video đầu vào trước khi chạy xử lý tự động")
        self.ffmpeg.validate()
        Path(self.settings.output_dir).mkdir(parents=True, exist_ok=True)
        Path(self.settings.cache_dir).mkdir(parents=True, exist_ok=True)

        metadata = self.ffmpeg.probe(str(source))
        original = project.subtitles.get("original")
        needs_audio_for_asr = self._needs_original_track(options) and (
            options.run_asr or not (original and original.segments)
        )
        self.ffmpeg.validate_media_metadata(
            metadata,
            require_video=True,
            require_audio=needs_audio_for_asr,
        )
        project.set_media(metadata)
        video_signature = self._video_signature(source)
        self.video_signature = video_signature
        self.video_cache_dir = Path(self.settings.cache_dir) / "auto_pipeline" / video_signature
        self.video_cache_dir.mkdir(parents=True, exist_ok=True)
        self.input_size_bytes = self._safe_size(source)

        asr_available = find_spec("faster_whisper") is not None
        tts_provider = self.settings.tts_provider or "melo"
        if tts_provider == "silent":
            tts_available = True
        elif tts_provider in {"pyttsx3", "system"}:
            tts_available = find_spec("pyttsx3") is not None
        else:
            tts_available = (
                make_tts_runtime_provider(
                    tts_provider,
                    piper_path=getattr(self.settings, "piper_path", "piper"),
                    piper_model_path=getattr(self.settings, "piper_model_path", ""),
                    ffmpeg_path=getattr(self.settings, "ffmpeg_path", "ffmpeg"),
                    ffprobe_path=getattr(self.settings, "ffprobe_path", "ffprobe"),
                    nghitts_enabled=bool(getattr(self.settings, "nghitts_enabled", False)),
                    nghitts_mode=str(getattr(self.settings, "nghitts_mode", "local")),
                    nghitts_url=str(getattr(self.settings, "nghitts_url", "http://localhost:5173")),
                    nghitts_model_dir=str(
                        getattr(self.settings, "nghitts_model_dir", "third_party/nghitts/public/tts-model/vi")
                    ),
                    nghitts_fallback_edge_tts=bool(getattr(self.settings, "nghitts_fallback_edge_tts", True)),
                )
                .check_available()
                .available
            )
        translation_provider = self.settings.translation_provider or "google"
        requests_available = find_spec("requests") is not None
        audio_streams = ", ".join(
            f"#{item.index}:{item.codec or '?'}:{item.language or 'und'}" for item in metadata.audio_streams
        )
        self._emit_log(f"[auto] input_file={metadata.path}")
        self._emit_log(f"[auto] input_content_hash={video_signature}")
        self._emit_log(
            f"[auto] input_duration_seconds={metadata.duration} "
            f"resolution={metadata.width}x{metadata.height} fps={metadata.fps}"
        )
        self._emit_log(f"[auto] audio_streams={audio_streams or 'none'}")
        self._emit_log(f"[auto] output_dir={self.settings.output_dir}")
        self._emit_log(f"[auto] cache_dir={self.video_cache_dir}")
        self._emit_log(
            f"[auto] ffmpeg={self.settings.ffmpeg_path} ffprobe={self.settings.ffprobe_path} "
            f"asr_model={self.settings.asr_model} asr_available={asr_available}"
        )
        self._emit_log(
            f"[auto] translation_provider={translation_provider} requests_available={requests_available} "
            f"tts_provider={tts_provider} tts_available={tts_available}"
        )
        return "Đã kiểm tra video, ffmpeg/ffprobe, output/cache và engine"

    def extract_audio(self, project: Project, *, reuse_cache: bool = True) -> Path:
        self._check_cancel()
        if not project.source_video:
            raise ValidationError("Chưa chọn video đầu vào để tách audio STT")
        metadata = self.ffmpeg.probe_video(project.source_video, require_audio=True)
        if project.metadata is None:
            project.set_media(metadata)
        source = Path(project.source_video)
        signature = self.video_signature or self._video_signature(source)
        self.video_signature = signature
        audio_path = self._audio_cache_path(signature)
        manifest_path = self._audio_cache_manifest_path(signature)
        if reuse_cache and self._valid_audio_cache(audio_path, manifest_path, source, signature):
            self._emit_log(f"[auto] extract_audio_cache_reused={audio_path} source_hash={signature}")
            self._record_cache("audio", hit=True)
            return audio_path
        command = self.builder.build_extract_audio(project.source_video, str(audio_path))
        self._emit_log(f"[auto] extract_audio_command={format_command(command)}")
        try:
            self.ffmpeg.run_command(command, on_stderr=self._emit_log, cancel_event=self.cancel_event)
        except OperationCancelledError:
            # Hủy giữa chừng: xóa audio cache + manifest dở dang để lần sau không dùng nhầm.
            cleanup_partial_file(audio_path)
            cleanup_partial_file(manifest_path)
            raise
        self._write_audio_cache_manifest(manifest_path, source, signature)
        self._emit_log(f"[auto] extract_audio_cache_saved={audio_path} source_hash={signature}")
        self._record_cache("audio", hit=False)
        return audio_path

    def transcribe_speech(self, project: Project, options: AutoPipelineOptions) -> str:
        self._check_cancel()
        cache_meta = self._transcript_cache_meta(project, options)
        cache_path = self._transcript_cache_path(cache_meta)
        track = self._load_transcript_cache(cache_path, cache_meta) if options.reuse_cache else None
        if track is not None:
            project.subtitles["original"] = track
            self._save_standard_transcript_segments(track, cache_meta)
            self._emit_step_progress("transcribe", 100, f"Dùng cache transcript: {cache_path.name}")
            self._emit_log(f"[auto] transcript_cache_reused={cache_path}")
            self._emit_log(f"[auto] transcribed_segment_count={len(track.segments)}")
            self._record_cache("asr", hit=True)
            return f"Dùng cache transcript ({len(track.segments)} dòng)"

        self._emit_step_progress("transcribe", 3, "Tách audio từ video")
        audio_path = self.extract_audio(project, reuse_cache=options.reuse_cache)
        self._emit_step_progress("transcribe", 8, "Chạy ASR")
        asr = self.asr_factory(self.settings.asr_model or DEFAULT_STT_PRESET, self.settings.asr_device)
        duration = project.metadata.duration if project.metadata else None
        track = asr.transcribe(
            str(audio_path),
            language=options.asr_language,
            duration_seconds=duration,
            on_progress=lambda value: self._emit_step_progress(
                "transcribe",
                8 + int(max(0, min(100, value)) * 0.92),
                f"ASR {value}%",
            ),
            should_cancel=self._is_cancelled,
        )
        project.subtitles["original"] = track
        self._save_standard_transcript_segments(track, cache_meta)
        self._write_transcript_cache(cache_path, cache_meta, track)
        self._emit_log(f"[auto] transcript_cache_saved={cache_path}")
        self._emit_log(f"[auto] transcribed_segment_count={len(track.segments)}")
        self._record_cache("asr", hit=False)
        return f"Nhận diện {len(track.segments)} dòng"

    def translate_segments(self, project: Project, options: AutoPipelineOptions) -> str:
        self._check_cancel()
        original = project.subtitles.get("original")
        if not original or not original.segments:
            raise ValidationError("Chưa có subtitle gốc để dịch")
        cache_path = self._translation_cache_path(original, options)
        if options.reuse_cache and cache_path.exists():
            track = SubtitleTrack.from_dict(json.loads(cache_path.read_text(encoding="utf-8")))
            track = self._save_standard_translated_segments(original, track, options)
            project.subtitles["translated"] = track
            self._emit_step_progress("translate", 100, f"Dùng cache bản dịch: {cache_path.name}")
            self._emit_log(f"[auto] translation_cache_reused={cache_path}")
            self._emit_log(f"[auto] translated_segment_count={len(track.segments)}")
            self._record_cache("translate", hit=True)
            return f"Dùng cache bản dịch ({len(track.segments)} dòng)"

        provider = self._make_translation_provider(options)
        source = options.source_language or provider.detect_language(
            " ".join(segment.text for segment in original.segments[:5])
        )
        target = options.target_language or "vi"
        self._emit_log(f"[auto] translation_source_language={source} target_language={target}")
        track = provider.translate_track(
            original,
            target,
            source_language=source,
            on_log=self._emit_log,
            should_pause=self._is_paused,
            on_progress=lambda completed, total, elapsed: self._emit_batch_progress(
                "translate",
                completed,
                total,
                elapsed,
                "Dịch",
            ),
            should_cancel=self._is_cancelled,
        )
        track = self._save_standard_translated_segments(original, track, options)
        project.subtitles["translated"] = track
        cache_path.write_text(json.dumps(track.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        self._emit_log(f"[auto] translation_cache_saved={cache_path}")
        self._emit_log(f"[auto] translated_segment_count={len(track.segments)}")
        self._record_cache("translate", hit=False)
        return f"Dịch {len(track.segments)} dòng"

    def _run_audio_and_mask_stage(self, project: Project, options: AutoPipelineOptions) -> dict[str, object]:
        def _run_tts_audio_branch() -> dict[str, object]:
            branch_tts_result: dict[str, object] = {}
            if self._needs_tts(options):
                dub_path = project.audio_mix.dub_path
                if options.run_tts or not (dub_path and Path(dub_path).exists()):
                    branch_tts_result = (
                        self._run_step(
                            "tts",
                            lambda: self.generate_tts_segments(project, options),
                        )
                        or {}
                    )
                else:
                    self._skip_step("tts", f"Dung file dub co san: {dub_path}")
                    branch_tts_result = {"merged": dub_path, "segments": [], "tts_units": 0}
                if self._needs_audio_config(options):
                    self._run_step("audio", lambda: self._build_and_process_audio(project, branch_tts_result, options))
                else:
                    self._run_step("audio", lambda: self.build_dub_track(project, branch_tts_result, options))
            else:
                self._skip_step("tts", "Che do hien tai khong can tao giong")
                if self._needs_audio_config(options):
                    self._run_step("audio", lambda: self.process_original_audio(project, options))
                else:
                    self._skip_step("audio", "Che do hien tai khong can ghep audio")
            return branch_tts_result

        def _run_mask_branch() -> None:
            if self._needs_mask(options):
                self._run_step("mask", lambda: self.mask_old_subtitle_region(project, options))
            else:
                self._skip_step("mask", "Khong bat che phu de cu")

        run_parallel = self._needs_mask(options) and (self._needs_tts(options) or self._needs_audio_config(options))
        if not run_parallel:
            tts_result = _run_tts_audio_branch()
            _run_mask_branch()
            return tts_result

        self._emit_log("[auto] parallel_stage=tts_audio_mask render_waits_for=audio,mask")
        tts_result: dict[str, object] = {}
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = {
                executor.submit(_run_tts_audio_branch): "tts_audio",
                executor.submit(_run_mask_branch): "mask",
            }
            for future in as_completed(futures):
                branch = futures[future]
                if branch == "tts_audio":
                    tts_result = future.result() or {}
                    self._emit_log("[auto] parallel_branch_done=tts_audio")
                else:
                    future.result()
                    self._emit_log("[auto] parallel_branch_done=mask")
        return tts_result

    def generate_tts_segments(self, project: Project, options: AutoPipelineOptions) -> dict[str, object]:
        self._check_cancel()
        track = project.subtitles.get("translated") or project.subtitles.get("original")
        if not track or not track.segments:
            raise ValidationError("Chưa có subtitle để tạo giọng đọc")

        provider_name = self.settings.tts_provider or "melo"
        provider_id = canonical_provider_id(provider_name)
        batch_lines = max(1, int(options.tts_batch_lines or self.settings.tts_batch_lines or 1))
        parallelism = max(1, int(options.tts_parallelism or self.settings.tts_parallelism or 1))
        if provider_id not in {"melo", "edge"}:
            batch_lines = 1
        else:
            parallelism = min(parallelism, 3 if provider_id == "edge" else 2)
        cache_key = self._tts_cache_key(track, options)
        tts_root = self.video_cache_dir / "tts" / cache_key
        output_dir = tts_root / "segments"
        merged_output = tts_root / "tts_dub.wav"
        meta_path = tts_root / "tts_meta.json"
        effective_batch_lines = batch_lines
        expected_meta = {
            "track": self._track_signature(track, use_translation=True),
            "provider": provider_name,
            "voice": options.voice,
            "rate": options.tts_rate,
            "pitch": options.tts_pitch,
            "batch_lines": effective_batch_lines,
        }
        if (
            options.reuse_cache
            and merged_output.exists()
            and (
                self._json_matches(meta_path, expected_meta)
                or self._json_matches(meta_path, self._edge_tts_safe_meta(expected_meta, provider_name))
            )
        ):
            project.audio_mix.dub_path = str(merged_output)
            self._emit_step_progress("tts", 100, f"Dùng cache TTS: {merged_output.name}")
            self._emit_log(f"[auto] tts_cache_reused={merged_output}")
            self._record_cache("tts", hit=True)
            return {
                "segments": [],
                "merged": str(merged_output),
                "tts_units": 0,
                "source_segments": len(track.segments),
            }

        tts_root.mkdir(parents=True, exist_ok=True)
        self._record_cache("tts", hit=False)
        provider = self.tts_factory(provider_name)
        pipeline = TtsPipeline(provider, self.ffmpeg, self.builder)

        def _run_tts(pass_output_dir: Path, *, pass_parallelism: int, pass_batch_lines: int):
            self._emit_log(
                f"[auto] tts_provider={provider_name} voice={options.voice} "
                f"parallelism={pass_parallelism} batch_lines={pass_batch_lines}"
            )
            return pipeline.generate_timeline_dub(
                track,
                str(pass_output_dir),
                str(merged_output),
                voice=options.voice,
                rate=options.tts_rate,
                pitch=options.tts_pitch,
                use_translation=True,
                parallelism=pass_parallelism,
                reuse_cache=options.reuse_cache,
                batch_lines=pass_batch_lines,
                on_tts_progress=lambda completed, total, elapsed: self._emit_batch_progress(
                    "tts",
                    completed,
                    total,
                    elapsed,
                    "TTS",
                ),
                on_status=lambda status: self._emit_step_progress("tts", 99, status),
                should_cancel=self._is_cancelled,
            )

        attempt_plan: list[tuple[Path, int, int]] = [
            (output_dir, parallelism, batch_lines),
        ]
        if provider_id == "edge":
            safe_passes = 30
            safe_parallelism = 1
            safe_batch_lines = 1
            if parallelism != safe_parallelism or batch_lines != safe_batch_lines:
                self._emit_log(
                    "[auto] edge_tts_fallback=true reason=retry_with_safe_params parallelism=1 batch_lines=1"
                )
            attempt_plan.extend(
                (tts_root / "segments_safe", safe_parallelism, safe_batch_lines) for _ in range(safe_passes)
            )

        last_error: Exception | None = None
        result: dict[str, object] | None = None
        for attempt_index, (pass_output_dir, pass_parallelism, pass_batch_lines) in enumerate(attempt_plan, start=1):
            try:
                result = _run_tts(
                    pass_output_dir,
                    pass_parallelism=pass_parallelism,
                    pass_batch_lines=pass_batch_lines,
                )
                effective_batch_lines = pass_batch_lines
                break
            except Exception as exc:
                last_error = exc
                if provider_id != "edge" or attempt_index >= len(attempt_plan):
                    raise
                self._emit_log(
                    f"[auto] edge_tts_pass_retry attempt={attempt_index + 1}/{len(attempt_plan)} after_error={exc}"
                )
                sleep(min(8, attempt_index * 2))
        if result is None:
            raise last_error or AppError("TTS thất bại")
        expected_meta["batch_lines"] = effective_batch_lines
        meta_path.write_text(json.dumps(expected_meta, ensure_ascii=False, indent=2), encoding="utf-8")
        project.audio_mix.dub_path = str(merged_output)
        self._emit_log(f"[auto] tts_segment_file_count={len(result.get('segments') or [])}")
        self._emit_log(f"[auto] tts_cache_dir={tts_root}")
        return result

    def build_dub_track(
        self,
        project: Project,
        tts_result: dict[str, object],
        options: AutoPipelineOptions,
    ) -> str:
        del options
        self._check_cancel()
        dub_path = str(tts_result.get("merged") or project.audio_mix.dub_path or "")
        if not dub_path or not Path(dub_path).exists():
            raise ValidationError("Chưa có file dub tiếng Việt để ghép audio")
        project.audio_mix.dub_path = dub_path
        duration = self.ffmpeg.probe_duration(dub_path)
        self._emit_log(f"[auto] dub_track_path={dub_path}")
        self._emit_log(f"[auto] dub_track_duration_seconds={duration}")
        with self._suppress_probe_errors():
            details = self.ffmpeg.probe_audio_details(dub_path, include_volume=False)
            self._emit_log(
                "[auto] dub_audio duration={duration} sample_rate={sample_rate} channels={channels} "
                "mean_db={mean_volume_db} max_db={max_volume_db}".format(**details)
            )
        return f"Track dub: {duration or '?'}s"

    def _build_and_process_audio(
        self,
        project: Project,
        tts_result: dict[str, object],
        options: AutoPipelineOptions,
    ) -> str:
        dub_detail = self.build_dub_track(project, tts_result, options)
        audio_detail = self.process_original_audio(project, options)
        return f"{dub_detail}; {audio_detail}"

    def process_original_audio(self, project: Project, options: AutoPipelineOptions) -> str:
        self._check_cancel()
        audio = project.audio_mix
        if audio.dub_path and Path(audio.dub_path).exists():
            audio.dub_audio_volume = max(float(audio.dub_audio_volume or 0.0), 1.35)
            with self._suppress_probe_errors():
                details = self.ffmpeg.probe_audio_details(audio.dub_path)
                recommended = self._recommended_dub_gain(audio, details)
                if recommended > audio.dub_audio_volume:
                    audio.dub_audio_volume = recommended

        mode = "keep-original"
        if audio.mute_original_audio:
            audio.original_audio_volume = 0.0
            mode = "mute-original-audio"
        elif options.process_original_audio and audio.dub_path:
            audio.duck_original_audio_when_dub = True
            if audio.original_audio_volume > 0.45:
                audio.original_audio_volume = 0.45
            mode = "duck-original-audio"
        if audio.dub_path:
            audio.amix_normalize = False

        # Normalize the FINAL mix to a consistent broadcast/social loudness target
        # (-16 LUFS via LOUDNORM_FILTER). Without this the output loudness drifts
        # after dub volume scaling + ducking, leaving clips noticeably quiet.
        audio.normalize_loudness = True

        self._emit_log(
            f"[auto] original_audio_mode={mode} original_audio_volume={audio.original_audio_volume} "
            f"dub_audio_volume={audio.dub_audio_volume} background_audio_volume={audio.background_music_volume} "
            f"mute_original_voice=false duck_original_audio={audio.duck_original_audio_when_dub} "
            f"normalize_loudness={audio.normalize_loudness}"
        )
        return f"Audio gốc: {mode}"

    def mask_old_subtitle_region(self, project: Project, options: AutoPipelineOptions) -> str:
        self._check_cancel()
        render = project.render_config
        if not options.mask_old_subtitles:
            render.old_subtitle_mask_enabled = False
            return "Không che subtitle cũ"
        width = project.metadata.width if project.metadata else None
        height = project.metadata.height if project.metadata else None
        canvas_width, canvas_height = resolve_canvas_size(
            project.video_transform,
            source_width=width,
            source_height=height,
        )
        render.subtitle_canvas_width = canvas_width
        render.subtitle_canvas_height = canvas_height
        render.old_subtitle_mask_enabled = True
        text_processing_dir = self.video_cache_dir / "text_processing"
        try:
            result = VideoTextProcessingPipeline(
                ffmpeg_path=self.settings.ffmpeg_path,
                ffprobe_path=self.settings.ffprobe_path,
            ).process(
                project.source_video,
                text_processing_dir,
                options=VideoTextProcessingOptions(
                    enabled=True,
                    sample_interval=1.0,
                    min_confidence=45.0,
                    max_frames=80,
                    padding=22,
                    remove_mode="blur",
                    box_opacity=0.94,
                    blur_strength=max(int(render.old_subtitle_mask_blur_strength or 0), 34),
                    crf=max(20, min(26, int(render.crf or 23))),
                    preset="ultrafast",
                    reuse_cache=bool(options.reuse_cache),
                    prefer_visual_detector=True,
                    remove_watermarks=True,
                    verification_passes=0,
                    verification_sample_interval=0.45,
                    verification_min_confidence=28.0,
                ),
                cancel_event=self.cancel_event,
                on_log=self._emit_log,
            )
            project.presets["text_processing"] = result.to_dict()
            if (
                result.processed_video_path
                and Path(result.processed_video_path).exists()
                and result.removed_region_count > 0
            ):
                project.presets["text_removed_video"] = result.processed_video_path
                render.old_subtitle_mask_enabled = False
                render.old_subtitle_mask_mode = "off"
                self._emit_log(
                    f"[auto] text_removed_video={result.processed_video_path} "
                    f"ocr_regions={result.timeline_count} removed_regions={result.removed_region_count}"
                )
                return f"Đã OCR và xóa/làm mờ {result.removed_region_count} vùng chữ gốc"
            self._emit_log(f"[auto] text_processing_no_regions warnings={'; '.join(result.warnings[-3:])}")
        except Exception as exc:
            # Xóa chữ gốc bằng OCR là bước tăng cường, không bắt buộc: nếu lỗi (thiếu
            # OCR engine, frame hỏng...) vẫn tiếp tục render mà không che vùng đáy.
            # Đã ghi log để debug; cố tình không raise để giữ luồng pipeline.
            self._emit_log(f"[auto] text_processing_failed no_bottom_fallback=true error={exc}")
        render.old_subtitle_mask_enabled = False
        render.old_subtitle_mask_mode = "off"
        self._emit_log(
            "[auto] mask_old_subtitles=false reason=no_precise_text_bbox; "
            "không phủ mờ cả vùng đáy khi OCR/visual detector không tìm thấy chữ."
        )
        return "Không tìm thấy bbox chữ gốc ổn định, đã bỏ qua che vùng đáy."

    def build_vietnamese_subtitle(self, project: Project, options: AutoPipelineOptions) -> dict[str, str]:
        self._check_cancel()
        track = project.subtitles.get("translated") or project.subtitles.get("original")
        if not track or not track.segments:
            raise ValidationError("Chưa có subtitle để render")
        render = project.render_config
        canvas_width, canvas_height = resolve_canvas_size(
            project.video_transform,
            source_width=project.metadata.width if project.metadata else None,
            source_height=project.metadata.height if project.metadata else None,
        )
        render.subtitle_canvas_width = canvas_width
        render.subtitle_canvas_height = canvas_height
        render.subtitle_region_blur_expr = (
            self.subtitle_service.build_visibility_expression(track) if render.subtitle_region_blur_enabled else ""
        )
        srt_path = self.video_cache_dir / "vietnamese_subtitle.srt"
        vtt_path = self.video_cache_dir / "vietnamese_subtitle.vtt"
        json_path = self.video_cache_dir / "bilingual_subtitle.json"
        ass_path = self.video_cache_dir / "vietnamese_subtitle.ass"
        target_subtitle_dir = self.video_cache_dir / "target_subtitle"
        translated_segments_json = self.video_cache_dir / "translated_segments.json"
        voice_timeline_json = self.video_cache_dir / "tts" / self._tts_cache_key(track, options) / "voice_timeline.json"
        text_region_timeline_json = self._find_first_existing(
            [
                self.video_cache_dir / "text_processing" / "text_region_timeline.json",
                self.video_cache_dir / "text_region_timeline.json",
            ]
        )
        self.subtitle_service.export_file(track, str(srt_path), use_translation=True)
        self.subtitle_service.export_file(track, str(vtt_path), use_translation=True)
        self.subtitle_service.export_bilingual_json(track, str(json_path))
        self.subtitle_service.export_overlay_ass(
            track,
            str(ass_path),
            use_translation=True,
            video_width=canvas_width,
            video_height=canvas_height,
            render=render,
        )
        if translated_segments_json.exists():
            target_result = TargetSubtitleGenerator().generate(
                translated_segments_json,
                target_subtitle_dir,
                voice_timeline_json=voice_timeline_json if voice_timeline_json.exists() else None,
                text_region_timeline_json=text_region_timeline_json,
                options=TargetSubtitleOptions(
                    position="auto",
                    video_width=canvas_width,
                    video_height=canvas_height,
                    max_chars_per_line=32,
                    max_lines=2,
                ),
                on_log=self._emit_log,
            )
            ass_path = Path(target_result.ass_path)
            srt_path = Path(target_result.srt_path)
            self._emit_log(
                f"[auto] target_subtitle_ass={ass_path} target_subtitle_srt={srt_path} "
                f"position_changed={target_result.position_changed_count}"
            )
        render.subtitle_path = str(ass_path)
        render.burn_subtitles = options.burn_new_subtitles
        stats = self.subtitle_service.describe_track(track)
        self._emit_log(
            f"[auto] subtitle_file_ass={ass_path} subtitle_file_srt={srt_path} "
            f"subtitle_file_vtt={vtt_path} bilingual_json={json_path} "
            f"subtitle_count={stats['count']} first_ms={stats['first_start_ms']} last_ms={stats['last_end_ms']}"
        )
        return {"ass": str(ass_path), "srt": str(srt_path), "vtt": str(vtt_path), "json": str(json_path)}

    def render_final_video(self, project: Project, options: AutoPipelineOptions):
        self._check_cancel()
        output_path = self._resolve_output_path(project)
        render = self._build_final_render_config(project, output_path, options)
        project.render_config = render
        expected_seconds = self._expected_render_duration_seconds(project, render)
        # Encoder thực tế dùng để render, phục vụ tóm tắt metrics.
        self.render_encoder = f"{render.encoder}{' (gpu)' if render.use_gpu else ''}"
        self._emit_log(f"[auto] final_output_path={output_path}")
        self._emit_log(f"[auto] final_render_mode={render.quality} preview_seconds={render.preview_seconds}")
        self._emit_log(f"[auto] final_render_encoder={self.render_encoder} crf={render.crf} preset={render.preset}")
        if options.reuse_cache and self._valid_render_output(output_path, project, render):
            self._emit_step_progress("export", 100, f"Dùng output đã render: {Path(output_path).name}")
            self._emit_log(f"[auto] final_render_cache_reused={output_path}")
            self._record_cache("render", hit=True)
            self.output_size_bytes = self._safe_size(output_path)
            return RenderResult(output_path=output_path, command=[], exit_code=0)
        self._record_cache("render", hit=False)
        render_input_video = self._resolve_render_input_video(project)
        if render_input_video != project.source_video:
            self._emit_log(f"[auto] render_input_video={render_input_video}")
        sync_report = self._write_final_sync_report(project, render, output_path, options)
        command = self.render_pipeline.build_command(
            render_input_video,
            output_path,
            project.video_transform,
            project.audio_mix,
            render,
        )
        self._emit_log(f"[auto] final_ffmpeg_command={format_command(command)}")
        self._emit_step_progress("export", 1, f"Khởi tạo render {Path(output_path).name}")

        def _on_render_log(line: str) -> None:
            self._emit_log(line)
            progress = self._parse_render_progress(line, expected_seconds, output_path, render)
            if progress is None:
                return
            percent, detail = progress
            self._emit_step_progress("export", percent, detail)

        result = self.render_pipeline.render(
            render_input_video,
            output_path,
            project.video_transform,
            project.audio_mix,
            render,
            on_log=_on_render_log,
            cancel_event=self.cancel_event,
        )
        output_duration = self.ffmpeg.probe_duration(output_path)
        self._emit_log(f"[auto] final_output_duration_seconds={output_duration}")
        self.output_size_bytes = self._safe_size(output_path)
        self._validate_output_duration(project, output_duration, render)
        if sync_report is not None:
            FinalSyncRenderer(self.ffmpeg).update_after_render(
                sync_report,
                output_video=output_path,
                source_video=project.source_video,
                output_dir=self.video_cache_dir / "final_sync",
                duration_tolerance=0.3,
                on_log=self._emit_log,
            )
        return result

    def _write_final_sync_report(
        self,
        project: Project,
        render: RenderConfig,
        output_path: str,
        options: AutoPipelineOptions,
    ):
        del output_path
        try:
            transcript_json = self.video_cache_dir / "transcript_segments.json"
            translated_json = self.video_cache_dir / "translated_segments.json"
            target_subtitle_dir = self.video_cache_dir / "target_subtitle"
            subtitle_ass = (
                Path(render.subtitle_path) if render.subtitle_path else target_subtitle_dir / "subtitle_target.ass"
            )
            subtitle_srt = target_subtitle_dir / "subtitle_target.srt"
            text_region_json = self._find_first_existing(
                [
                    self.video_cache_dir / "text_region_timeline.json",
                    self.video_cache_dir / "text_processing" / "text_region_timeline.json",
                ]
            )
            voice_timeline_json = self._find_first_existing(
                [
                    self.video_cache_dir / "voice_timeline.json",
                    *self.video_cache_dir.glob("tts/**/voice_timeline.json"),
                ]
            )
            final_audio = self._find_first_existing(
                [
                    self.video_cache_dir / "final_audio.aac",
                    self.video_cache_dir / "final_audio.wav",
                    self.video_cache_dir / "audio" / "final_audio.aac",
                    self.video_cache_dir / "audio" / "final_audio.wav",
                ]
            )
            processed_video = self._find_first_existing(
                [
                    Path(str(project.presets.get("text_removed_video") or ""))
                    if isinstance(project.presets, dict)
                    else Path(""),
                    self.video_cache_dir / "text_processing" / "text_removed.mp4",
                    self.video_cache_dir / "text_removed.mp4",
                    self.video_cache_dir / "text_blurred.mp4",
                    self.video_cache_dir / "old_text_removed.mp4",
                    self.video_cache_dir / "masked_source.mp4",
                ]
            )
            if processed_video is None:
                processed_video = Path(project.source_video)
            text_removal_report = self._find_first_existing(
                [
                    self.video_cache_dir / "text_processing" / "text_removal_report.json",
                    self.video_cache_dir / "text_removal_report.json",
                    self.video_cache_dir / "text_removed_report.json",
                ]
            )
            report = FinalSyncRenderer(self.ffmpeg).check_before_render(
                source_video=project.source_video,
                processed_video=str(processed_video),
                final_audio=str(final_audio or project.audio_mix.dub_path or ""),
                subtitle_ass=str(subtitle_ass if subtitle_ass.exists() else ""),
                subtitle_srt=str(subtitle_srt if subtitle_srt.exists() else ""),
                transcript_segments_json=str(transcript_json if transcript_json.exists() else ""),
                translated_segments_json=str(translated_json if translated_json.exists() else ""),
                voice_timeline_json=str(voice_timeline_json or ""),
                text_region_timeline_json=str(text_region_json or ""),
                text_removal_report_json=str(text_removal_report or ""),
                text_removal_configured=bool(render.old_subtitle_mask_enabled),
                output_dir=self.video_cache_dir / "final_sync",
                options=FinalSyncCheckOptions(
                    require_voice_segments=False,
                    require_final_audio=False,
                    require_text_removed=bool(options.mask_old_subtitles),
                    require_subtitle_segments=bool(render.burn_subtitles),
                ),
                on_log=self._emit_log,
            )
            if report.critical_error_count:
                self._emit_log(
                    f"[auto] final_sync_warning errors={report.critical_error_count} "
                    f"warnings={report.warning_count} report={report.report_txt_path}"
                )
            else:
                self._emit_log(f"[auto] final_sync_ok report={report.report_txt_path}")
            return report
        except Exception as exc:
            self._emit_log(f"[auto] final_sync_report_failed={exc}")
            return None

    def _build_final_render_config(
        self,
        project: Project,
        output_path: str,
        options: AutoPipelineOptions,
    ) -> RenderConfig:
        source = project.render_config
        render = RenderConfig.final(output_path)
        for key in RenderConfig.__dataclass_fields__:
            if key in {"output_path", "quality", "preview_seconds"}:
                continue
            setattr(render, key, getattr(source, key))
        render.output_path = output_path
        render.quality = "final"
        render.preview_seconds = 0
        render.burn_subtitles = bool(
            options.mode != "audio_only" and options.burn_new_subtitles and source.subtitle_path
        )
        if not render.burn_subtitles:
            render.subtitle_path = ""
            render.subtitle_region_blur_expr = ""
        if not options.mask_old_subtitles:
            render.old_subtitle_mask_enabled = False
        # Ensure small sources are upscaled to at least 1080p on the short side
        # for a sharper, feed-ready export. Larger sources and explicit aspect/
        # scale presets are left untouched by the builder.
        if not render.min_output_short_side:
            render.min_output_short_side = 1080
        render.use_timeline_range = bool(source.use_timeline_range)
        render.clip_start_ms = int(project.timeline.get("in_ms") or source.clip_start_ms or 0)
        render.clip_end_ms = project.timeline.get("out_ms", source.clip_end_ms)
        if project.metadata and project.metadata.duration:
            render.expected_output_duration_ms = int(float(project.metadata.duration) * 1000)
        return render

    def _resolve_output_path(self, project: Project) -> str:
        current = project.render_config.output_path.strip()
        if current and not current.endswith("_preview.mp4"):
            return current
        safe_name = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in project.name).strip("_")
        return str(Path(self.settings.output_dir) / f"{safe_name or project.project_id}_auto_vi.mp4")

    def _resolve_render_input_video(self, project: Project) -> str:
        processed = ""
        if isinstance(project.presets, dict):
            processed = str(project.presets.get("text_removed_video") or "")
        if processed and Path(processed).exists():
            return processed
        return project.source_video

    def _validate_output_duration(
        self,
        project: Project,
        output_duration: float | None,
        render: RenderConfig,
    ) -> None:
        if output_duration is None or not project.metadata or not project.metadata.duration:
            return
        expected = project.metadata.duration
        if render.use_timeline_range and render.clip_duration_ms() is not None:
            expected = render.clip_duration_ms() / 1000
        tolerance = max(1.0, float(expected) * 0.01)
        if abs(float(output_duration) - float(expected)) > tolerance:
            raise AppError(f"Duration output lệch nguồn: output={output_duration:.3f}s expected={expected:.3f}s")

    def _valid_render_output(self, output_path: str, project: Project, render: RenderConfig) -> bool:
        path = Path(output_path)
        if not path.exists() or not path.is_file() or path.stat().st_size <= 0:
            return False
        try:
            output_duration = self.ffmpeg.probe_duration(output_path)
            self._validate_output_duration(project, output_duration, render)
        except Exception as exc:
            self._emit_log(f"[auto] final_render_cache_invalid={output_path} reason={exc}")
            return False
        return True

    def _needs_original_track(self, options: AutoPipelineOptions) -> bool:
        return options.mode in {
            "auto_full",
            "subtitle_only",
            "translate_only",
            "voice_only",
            "audio_only",
            "full_export",
        }

    def _needs_translation(self, options: AutoPipelineOptions) -> bool:
        return options.mode in {"auto_full", "translate_only", "voice_only", "audio_only", "full_export"}

    def _needs_tts(self, options: AutoPipelineOptions) -> bool:
        return options.mode in {"auto_full", "voice_only", "audio_only", "full_export"}

    def _needs_audio_config(self, options: AutoPipelineOptions) -> bool:
        return options.mode in {"auto_full", "audio_only", "full_export"} and options.process_original_audio

    def _needs_mask(self, options: AutoPipelineOptions) -> bool:
        return options.mode in {"auto_full", "full_export"} and options.mask_old_subtitles

    def _needs_subtitle_asset(self, options: AutoPipelineOptions) -> bool:
        return (
            options.mode in {"auto_full", "subtitle_only", "translate_only", "full_export"}
            and options.burn_new_subtitles
        )

    def _needs_export(self, options: AutoPipelineOptions) -> bool:
        return options.mode in {"auto_full", "audio_only", "full_export"} and options.export_video

    def _run_step(self, key: str, fn: Callable[[], Any]) -> Any:
        self.current_step = key
        self._start_step(key)
        try:
            result = fn()
        except AppError as exc:
            # Đã là lỗi thân thiện: giữ nguyên message/details, không bọc thêm tầng.
            self._fail_step(key, exc.message)
            raise
        except Exception as exc:
            self._fail_step(key, str(exc))
            label = self.step_states.get(key, {}).get("label", key)
            hint = hint_for_error(exc)
            message = f"{label} thất bại: {exc}"
            if hint:
                message = f"{message}. Gợi ý: {hint}"
            raise AppError(message, details=f"{type(exc).__name__}: {exc}") from exc
        self._complete_step(key, self._describe_step_result(result))
        return result

    def _start_step(self, key: str) -> None:
        self._set_step(key, "running", "Đang chạy", 0)
        self._emit_log(f"[auto] step_start={key}")

    def _complete_step(self, key: str, detail: str) -> None:
        self._set_step(key, "done", detail, 100)
        self._emit_log(f"[auto] step_done={key} detail={detail}")

    def _skip_step(self, key: str, detail: str) -> None:
        self._set_step(key, "skipped", detail, 100)
        self._emit_log(f"[auto] step_skipped={key} detail={detail}")

    def _fail_step(self, key: str, detail: str) -> None:
        self._set_step(key, "failed", detail, self.step_states.get(key, {}).get("progress", 0))
        self._emit_log(f"[auto] step_failed={key} detail={detail}")

    def _emit_step_progress(self, key: str, progress: int, detail: str) -> None:
        self._set_step(key, "running", detail, progress)

    def _emit_batch_progress(
        self,
        key: str,
        completed: int,
        total: int,
        elapsed: float,
        label: str,
    ) -> None:
        percent = int((completed / total) * 100) if total else 100
        speed = completed / elapsed if completed and elapsed > 0 else 0.0
        self._emit_step_progress(
            key,
            percent,
            f"{label} {completed}/{total} ({percent}%) - {speed:.2f} dòng/giây",
        )

    def _make_translation_provider(self, options: AutoPipelineOptions) -> TranslationService:
        del options
        config = AiTranslationConfig.from_settings(
            self.settings,
            api_key=get_env_secret(GROQ_API_KEY_ENV) or get_env_secret(KROUTER_API_KEY_ENV),
            cache_dir=str(self.video_cache_dir),
        )
        try:
            return self.translation_factory(self.settings.translation_provider, config)  # type: ignore[misc]
        except TypeError:
            return self.translation_factory(self.settings.translation_provider)

    def _expected_render_duration_seconds(self, project: Project, render: RenderConfig) -> float | None:
        duration: float | None = None
        if render.use_timeline_range and render.clip_duration_ms() is not None:
            duration = render.clip_duration_ms() / 1000
        elif render.expected_output_duration_ms:
            duration = render.expected_output_duration_ms / 1000
        elif project.metadata and project.metadata.duration:
            duration = float(project.metadata.duration)
        if render.quality == "preview" and render.preview_seconds > 0:
            preview_duration = float(render.preview_seconds)
            duration = min(duration, preview_duration) if duration else preview_duration
        return duration

    def _parse_render_progress(
        self,
        line: str,
        expected_seconds: float | None,
        output_path: str,
        render: RenderConfig,
    ) -> tuple[int, str] | None:
        if not expected_seconds or expected_seconds <= 0:
            return None
        if line.startswith("[render]"):
            return None
        current_seconds = parse_ffmpeg_time_seconds(line)
        if current_seconds is None:
            return None
        percent = render_progress_percent(current_seconds, expected_seconds)
        quality_label = "xem thử" if render.quality == "preview" else "bản cuối"
        detail = (
            f"Đang xuất {quality_label} {Path(output_path).name} - "
            f"{percent}% ({self._format_seconds(current_seconds)} / {self._format_seconds(expected_seconds)})"
        )
        speed = parse_ffmpeg_speed(line)
        if speed:
            detail += f" | speed={speed}"
        return percent, detail

    def _format_seconds(self, total_seconds: float) -> str:
        seconds = max(int(total_seconds), 0)
        minutes, seconds = divmod(seconds, 60)
        hours, minutes = divmod(minutes, 60)
        if hours:
            return f"{hours:02}:{minutes:02}:{seconds:02}"
        return f"{minutes:02}:{seconds:02}"

    def _find_first_existing(self, candidates) -> Path | None:
        for candidate in candidates:
            path = Path(candidate)
            if path.exists() and path.is_file():
                return path
        return None

    def _set_step(self, key: str, status: str, detail: str, progress: int) -> None:
        with self._state_lock:
            if key not in self.step_states:
                return
            progress = max(0, min(100, int(progress)))
            current = self.step_states[key]
            if (
                current.get("status") == status
                and int(current.get("progress") or 0) == progress
                and str(current.get("detail") or "") == detail
            ):
                return
            self._record_step_timing(current, status)
            current.update(status=status, progress=progress, detail=detail)
            if not (key == "prepare" and status == "done"):
                self._write_resume_checkpoint("running")
            self._emit_event("step", key, detail, progress)

    def _record_step_timing(self, state: dict[str, Any], new_status: str) -> None:
        """Ghi started_at/ended_at/duration thực tế khi bước đổi trạng thái.

        - Chuyển sang "running" lần đầu -> đóng dấu started_at.
        - Chuyển sang trạng thái kết thúc (done/skipped/failed) -> đóng dấu ended_at
          và tính duration_seconds (skipped coi như 0 nếu chưa từng chạy).
        """
        now = monotonic()
        previous = str(state.get("status") or "pending")
        if new_status == "running" and state.get("started_at") is None:
            state["started_at"] = now
        if new_status in {"done", "skipped", "failed"} and state.get("ended_at") is None:
            started = state.get("started_at")
            if started is None:
                # Bước bị bỏ qua mà chưa từng chạy: thời lượng 0.
                state["started_at"] = now
                started = now
            state["ended_at"] = now
            state["duration_seconds"] = round(max(0.0, now - float(started)), 4)
            self._emit_log(
                f"[auto] step_duration={self._step_key_of(state)} "
                f"seconds={state['duration_seconds']} from={previous}"
            )

    def _step_key_of(self, state: dict[str, Any]) -> str:
        for key, value in self.step_states.items():
            if value is state:
                return key
        return "?"

    def _emit_event(self, event_type: str, key: str, detail: str, progress: int) -> None:
        overall = self._overall_percent(key, progress)
        eta = self._eta_seconds(overall)
        if self.on_event:
            elapsed = max(0.0, monotonic() - self.started_at) if self.started_at else 0.0
            step_label = next((label for skey, label in PIPELINE_STEPS if skey == key), key)
            step_duration = None
            with self._state_lock:
                state = self.step_states.get(key)
                if state is not None:
                    step_duration = state.get("duration_seconds")
            self.on_event(
                {
                    "type": event_type,
                    "step": key,
                    "step_label": step_label,
                    "detail": detail,
                    "step_percent": progress,
                    "step_duration_seconds": step_duration,
                    "overall_percent": overall,
                    "eta_seconds": eta,
                    "elapsed_seconds": int(elapsed),
                    "steps": self._copy_step_states(),
                }
            )

    def _overall_percent(self, key: str, progress: int) -> int:
        keys = [item[0] for item in PIPELINE_STEPS]
        if key not in keys:
            return 0
        index = keys.index(key)
        return max(0, min(100, int(((index + progress / 100) / len(keys)) * 100)))

    def _eta_seconds(self, overall_percent: int) -> int | None:
        """Ước lượng thời gian còn lại theo trọng số thời gian thực.

        Hiệu chỉnh "giây trên mỗi đơn vị trọng số" từ các bước đã chạy xong, rồi
        áp cho bước đang chạy (theo % hiện tại) và các bước chưa chạy (theo trọng
        số). Khi chưa có bước nào xong thì fallback về ước lượng tuyến tính cũ.
        """
        if overall_percent <= 0:
            return None

        with self._state_lock:
            states = {key: dict(value) for key, value in self.step_states.items()}

        realized_seconds = 0.0
        realized_weight = 0.0
        for key, state in states.items():
            if state.get("status") == "done" and state.get("duration_seconds") is not None:
                weight = DEFAULT_STEP_WEIGHTS.get(key, 1.0)
                if weight > 0:
                    realized_seconds += float(state["duration_seconds"])
                    realized_weight += weight

        # Chưa có bước nào xong để hiệu chỉnh -> dùng ước lượng tuyến tính cũ.
        if realized_weight <= 0:
            elapsed = monotonic() - self.started_at
            remaining = elapsed * (100 - overall_percent) / overall_percent
            return int(remaining) if remaining > 0 else None

        seconds_per_weight = realized_seconds / realized_weight
        now = monotonic()
        remaining = 0.0
        for key, state in states.items():
            status = state.get("status")
            weight = DEFAULT_STEP_WEIGHTS.get(key, 1.0)
            if status in {"done", "skipped"}:
                continue
            if status == "running":
                started = state.get("started_at")
                progress = float(state.get("progress") or 0)
                if started is not None and progress > 0:
                    elapsed_in_step = max(0.0, now - float(started))
                    predicted_total = elapsed_in_step * 100.0 / progress
                    remaining += max(0.0, predicted_total - elapsed_in_step)
                else:
                    remaining += weight * seconds_per_weight
            else:  # pending
                remaining += weight * seconds_per_weight
        if remaining <= 0:
            return None
        return int(remaining)

    def _emit_log(self, line: str) -> None:
        logger.info(line)
        self.logs.append(line)
        if self.on_log:
            self.on_log(line)

    def _record_cache(self, stage: str, hit: bool) -> None:
        """Ghi nhận cache hit/miss cho một giai đoạn và phát log có cấu trúc.

        Giữ nguyên các dòng "[auto] *_cache_reused/saved=..." ở nơi gọi để không
        phá test/log cũ; phần này chỉ bổ sung trạng thái máy-đọc-được song song.
        """
        self.cache_status[stage] = "hit" if hit else "miss"
        self._emit_structured("cache", stage=stage, result="hit" if hit else "miss")

    def _emit_structured(self, event_type: str, **fields: Any) -> None:
        """Phát một event có cấu trúc rõ ràng cho UI parse.

        Đi song song với các dòng log text "[auto] ..." hiện có. UI nào không quan
        tâm có thể bỏ qua dựa trên khoá "type". Không thay thế event "step".
        Đồng thời ghi vào file JSONL có cấu trúc để công cụ ngoài đọc được.
        """
        payload: dict[str, Any] = {"type": event_type, "step": self.current_step}
        payload.update(fields)
        if self.on_event:
            self.on_event(dict(payload))
        try:
            from app.core.logger import append_structured_event

            if self.video_signature:
                payload["source_hash"] = self.video_signature
            append_structured_event(f"auto_pipeline_{self.video_signature or 'session'}", payload)
        except Exception as exc:
            logger.debug("structured event skipped: %s", exc)

    def _safe_size(self, path: str | Path) -> int:
        try:
            candidate = Path(path)
            return int(candidate.stat().st_size) if candidate.is_file() else 0
        except OSError:
            return 0

    def _safe_probe_duration(self, path: str) -> float:
        if not path or not Path(path).exists():
            return 0.0
        try:
            return float(self.ffmpeg.probe_duration(path))
        except Exception:
            return 0.0

    def _step_durations(self) -> dict[str, dict[str, Any]]:
        with self._state_lock:
            return {
                key: {
                    "label": value.get("label", key),
                    "status": value.get("status", "pending"),
                    "duration_seconds": value.get("duration_seconds"),
                }
                for key, value in self.step_states.items()
            }

    def _build_metrics(self, result: AutoPipelineResult, project: Project, status: str, error: str = "") -> dict[str, Any]:
        total_seconds = round(max(0.0, monotonic() - self.started_at), 4) if self.started_at else 0.0
        steps = self._step_durations()
        # Tổng thời gian thực đo được của các bước (bỏ qua None).
        measured = {
            key: value["duration_seconds"]
            for key, value in steps.items()
            if value.get("duration_seconds") is not None
        }
        slowest = max(measured.items(), key=lambda item: item[1], default=("", 0.0))
        input_path = str(project.source_video or "")
        input_size = self.input_size_bytes or self._safe_size(input_path)
        output_size = self.output_size_bytes or self._safe_size(result.output_path)
        input_duration = float(project.metadata.duration) if project.metadata and project.metadata.duration else None
        output_duration = self._safe_probe_duration(result.output_path)
        return {
            "version": 1,
            "generated_at": _utc_now_iso(),
            "status": status,
            "error": error,
            "source_hash": self.video_signature,
            "total_seconds": total_seconds,
            "steps": steps,
            "slowest_step": {"step": slowest[0], "seconds": slowest[1]} if slowest[0] else {},
            "cache": dict(self.cache_status),
            "render_encoder": self.render_encoder,
            "input": {
                "path": input_path,
                "size_bytes": input_size,
                "duration_seconds": input_duration,
                "resolution": (
                    f"{project.metadata.width}x{project.metadata.height}"
                    if project.metadata and (project.metadata.width or project.metadata.height)
                    else ""
                ),
            },
            "output": {
                "path": result.output_path,
                "size_bytes": output_size,
                "duration_seconds": output_duration or None,
            },
        }

    def _finalize_metrics(self, result: AutoPipelineResult, project: Project, status: str, error: str = "") -> None:
        """Tổng hợp số liệu hiệu năng/cache và ghi metrics.json (máy-đọc-được)."""
        try:
            metrics = self._build_metrics(result, project, status, error)
        except Exception as exc:  # đo lường không được phép làm hỏng pipeline
            logger.info("Auto pipeline metrics skipped: %s", exc)
            return
        result.metrics = metrics
        try:
            metrics_path = self.video_cache_dir / "metrics.json"
            write_json(metrics_path, metrics)
            result.metrics_path = str(metrics_path)
            self._emit_log(
                f"[auto] metrics_written={metrics_path} total_seconds={metrics['total_seconds']} "
                f"status={status}"
            )
            self._emit_structured(
                "metrics",
                status=status,
                total_seconds=metrics["total_seconds"],
                metrics_path=str(metrics_path),
                cache=metrics["cache"],
                render_encoder=metrics["render_encoder"],
            )
        except Exception as exc:
            logger.info("Auto pipeline metrics file skipped: %s", exc)

    def _describe_step_result(self, result: Any) -> str:
        if result is None:
            return "Hoàn tất"
        if isinstance(result, str):
            return result
        if isinstance(result, dict):
            if "merged" in result and "tts_units" in result:
                merged = Path(str(result.get("merged") or ""))
                tts_units = int(result.get("tts_units") or 0)
                return f"Tạo {tts_units} đoạn TTS -> {merged.name or 'tts_dub.wav'}"
            if "ass" in result or "srt" in result:
                ass_path = Path(str(result.get("ass") or ""))
                return f"Tạo subtitle -> {ass_path.name or 'vietnamese_subtitle.ass'}"
        output_path = getattr(result, "output_path", "")
        if output_path:
            return f"Xuất video -> {Path(str(output_path)).name}"
        return "Hoàn tất"

    def _check_cancel(self) -> None:
        if self._is_cancelled():
            raise AppError("Đã hủy pipeline tự động")
        self._wait_if_paused()

    def _is_cancelled(self) -> bool:
        return bool(self.cancel_event and self.cancel_event.is_set())

    def _is_paused(self) -> bool:
        return bool(self.pause_event and self.pause_event.is_set())

    def _wait_if_paused(self) -> None:
        while self._is_paused():
            if self._is_cancelled():
                raise AppError("Đã hủy pipeline tự động")
            sleep(0.2)

    def _copy_step_states(self) -> dict[str, dict[str, Any]]:
        with self._state_lock:
            return {key: dict(value) for key, value in self.step_states.items()}

    def _checkpoint_path(self) -> Path:
        return self.video_cache_dir / "resume_checkpoint.json"

    def _options_fingerprint(self, options: AutoPipelineOptions) -> str:
        return hashlib.sha1(json.dumps(asdict(options), ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()

    def _write_resume_checkpoint(self, status: str, *, error: str = "") -> None:
        if not self.video_signature or self.current_project is None or self.current_options is None:
            return
        try:
            self.video_cache_dir.mkdir(parents=True, exist_ok=True)
            path = self._checkpoint_path()
            payload = {
                "version": 1,
                "status": status,
                "source_hash": self.video_signature,
                "options_fingerprint": self._options_fingerprint(self.current_options),
                "current_step": self.current_step,
                "error": error,
                "steps": self._copy_step_states(),
                "project": self.current_project.to_dict(),
            }
            tmp_path = path.with_suffix(path.suffix + ".tmp")
            tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp_path.replace(path)
        except Exception as exc:
            logger.info("Auto pipeline checkpoint skipped: %s", exc)

    def _restore_from_resume_checkpoint(self, project: Project, options: AutoPipelineOptions) -> None:
        path = self._checkpoint_path()
        if not path.exists():
            return
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                return
            if payload.get("source_hash") != self.video_signature:
                return
            if payload.get("options_fingerprint") != self._options_fingerprint(options):
                self._emit_log(f"[auto] resume_checkpoint_ignored={path} reason=options_changed")
                return
            restored_payload = payload.get("project")
            if not isinstance(restored_payload, dict):
                return
            restored = Project.from_dict(restored_payload)
        except Exception as exc:
            self._emit_log(f"[auto] resume_checkpoint_invalid={path} reason={exc}")
            return

        if project.metadata is None and restored.metadata is not None:
            project.metadata = restored.metadata
        for key, track in restored.subtitles.items():
            if key not in project.subtitles or not project.subtitles[key].segments:
                project.subtitles[key] = track
        if restored.audio_mix.dub_path and Path(restored.audio_mix.dub_path).exists():
            project.audio_mix.dub_path = restored.audio_mix.dub_path
            project.audio_mix.dub_audio_volume = restored.audio_mix.dub_audio_volume
            project.audio_mix.original_audio_volume = restored.audio_mix.original_audio_volume
            project.audio_mix.duck_original_audio_when_dub = restored.audio_mix.duck_original_audio_when_dub
        subtitle_path = restored.render_config.subtitle_path
        if subtitle_path and Path(subtitle_path).exists() and not project.render_config.subtitle_path:
            project.render_config.subtitle_path = subtitle_path
        if not project.timeline or project.timeline == {"in_ms": 0, "out_ms": None}:
            project.timeline = restored.timeline
        self._emit_log(
            f"[auto] resume_checkpoint_loaded={path} "
            f"status={payload.get('status') or ''} current_step={payload.get('current_step') or ''}"
        )

    def _video_signature(self, path: Path) -> str:
        """Token ngắn, an toàn cho tên thư mục/tệp cache (16 hex ký tự).

        Dẫn xuất từ chữ ký nhanh (size + mtime + đoạn mẫu) thay vì băm toàn bộ
        video. Khi nội dung/kích thước/mtime đổi -> token đổi -> cache miss.
        """
        raw = self._raw_video_signature(path)
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]

    def _raw_video_signature(self, path: Path) -> str:
        """Chữ ký gốc của video dùng cho cache nội bộ.

        Mặc định dùng :func:`fast_file_signature` (đầu/giữa/cuối + size + mtime).
        Khi tắt ``settings.fast_cache_signature`` sẽ fallback băm toàn bộ (full sha1)
        để an toàn tuyệt đối.
        """
        self._check_cancel()
        use_fast = bool(getattr(self.settings, "fast_cache_signature", True))
        return fast_file_signature(path, full=not use_fast)

    def _audio_cache_path(self, video_signature: str) -> Path:
        return self.video_cache_dir / f"asr_input_16k_mono_{video_signature}.wav"

    def _audio_cache_manifest_path(self, video_signature: str) -> Path:
        return self.video_cache_dir / f"asr_input_16k_mono_{video_signature}.json"

    def _valid_audio_cache(self, audio_path: Path, manifest_path: Path, source: Path, signature: str) -> bool:
        if not audio_path.exists() or audio_path.stat().st_size <= 44:
            return False
        if not manifest_path.exists():
            return False
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        if not isinstance(manifest, dict):
            return False
        # Định dạng audio phải khớp đúng tham số trích xuất.
        if not (
            manifest.get("sample_rate") == 16000
            and manifest.get("channels") == 1
            and manifest.get("format") == "pcm_s16le_wav"
        ):
            return False
        # Cache định dạng cũ (thiếu signature_raw) -> coi như miss để tạo lại an toàn.
        stored_raw = manifest.get("signature_raw")
        if not isinstance(stored_raw, str):
            return False
        try:
            current_raw = self._raw_video_signature(source)
        except OSError:
            return False
        # Cùng size+mtime+mẫu -> chuỗi giống nhau -> hit; đổi bất kỳ -> miss.
        return stored_raw == current_raw

    def _write_audio_cache_manifest(self, manifest_path: Path, source: Path, signature: str) -> None:
        stat = source.stat()
        manifest = {
            "source_path": str(source),
            "source_hash": signature,
            "signature_raw": self._raw_video_signature(source),
            "source_size": int(stat.st_size),
            "source_mtime_ns": int(stat.st_mtime_ns),
            "sample_rate": 16000,
            "channels": 1,
            "format": "pcm_s16le_wav",
        }
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    def _save_standard_transcript_segments(self, track: SubtitleTrack, meta: dict[str, Any]) -> Path:
        output = self.video_cache_dir / "transcript_segments.json"
        save_track_as_transcript_segments(
            track,
            output,
            source="auto_pipeline",
            extra_meta=meta,
            on_log=self._emit_log,
        )
        self._emit_log(f"[auto] transcript_segments_json={output}")
        return output

    def _save_standard_translated_segments(
        self,
        original: SubtitleTrack,
        translated: SubtitleTrack,
        options: AutoPipelineOptions,
    ) -> SubtitleTrack:
        target = options.target_language or translated.language or "vi"
        config = TranslationTimingConfig(target_language=target, max_chars_per_line=32, max_lines=2)
        input_json = self.video_cache_dir / "transcript_segments.json"
        output_json = self.video_cache_dir / "translated_segments.json"
        result = save_translated_track_as_segments(
            original,
            translated,
            output_json,
            target_language=target,
            config=config,
            input_json=str(input_json) if input_json.exists() else "",
            on_log=self._emit_log,
        )
        self._emit_log(f"[auto] translated_segments_json={output_json}")
        if result.failed_count:
            self._emit_log(f"[auto] translated_segments_failed_count={result.failed_count}")
            return translated
        return translated_segments_to_subtitle_track(result)

    def _transcript_cache_meta(self, project: Project, options: AutoPipelineOptions) -> dict[str, Any]:
        source = Path(project.source_video or "")
        signature = self.video_signature
        if not signature and source.exists():
            signature = self._video_signature(source)
            self.video_signature = signature
        model = str(self.settings.asr_model or DEFAULT_STT_PRESET).strip() or DEFAULT_STT_PRESET
        language = str(options.asr_language or "auto").strip() or "auto"
        device = str(self.settings.asr_device or "auto").strip() or "auto"
        return {
            "version": 2,
            "source_hash": signature,
            "model": model,
            "language": language,
            "device": device,
        }

    def _transcript_cache_path(self, meta: dict[str, Any]) -> Path:
        key_payload = {
            "source_hash": meta.get("source_hash", ""),
            "model": meta.get("model", ""),
            "language": meta.get("language", ""),
            "device": meta.get("device", ""),
        }
        key = hashlib.sha1(json.dumps(key_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]
        return self.video_cache_dir / f"transcript_{key}.json"

    def _load_transcript_cache(self, cache_path: Path, expected_meta: dict[str, Any]) -> SubtitleTrack | None:
        if not cache_path.exists():
            return None
        try:
            payload = json.loads(cache_path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("root is not an object")
            meta = payload.get("meta")
            if meta != expected_meta:
                raise ValueError("meta mismatch")
            track_data = payload.get("track")
            if not isinstance(track_data, dict):
                raise ValueError("missing track object")
            segments = track_data.get("segments")
            if not isinstance(segments, list):
                raise ValueError("track.segments is not a list")
            track = SubtitleTrack.from_dict(track_data)
        except Exception as exc:
            self._emit_log(f"[auto] transcript_cache_invalid={cache_path} reason={exc}")
            return None
        return track

    def _write_transcript_cache(self, cache_path: Path, meta: dict[str, Any], track: SubtitleTrack) -> None:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "meta": dict(meta),
            "track": track.to_dict(),
        }
        tmp_path = cache_path.with_suffix(cache_path.suffix + ".tmp")
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp_path.replace(cache_path)

    def _translation_cache_path(self, track: SubtitleTrack, options: AutoPipelineOptions) -> Path:
        source = options.source_language or "auto"
        target = options.target_language or "vi"
        provider = self.settings.translation_provider or "google"
        payload = {
            "track": self._track_signature(track, use_translation=False),
            "provider": provider,
            "source": source,
            "target": target,
        }
        if provider in {"krouter", "ai", "krouter-ai", "mmostore"}:
            payload.update(
                {
                    "base_url": self.settings.ai_translation_base_url,
                    "model": self.settings.ai_translation_model,
                    "glossary": self.settings.ai_translation_glossary,
                    "chunk_size": self.settings.ai_translation_chunk_size,
                    "overlap": self.settings.ai_translation_overlap,
                    "quality_check": self.settings.ai_translation_quality_check,
                }
            )
        key = hashlib.sha1(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]
        return self.video_cache_dir / f"translation_{key}.json"

    def _tts_cache_key(self, track: SubtitleTrack, options: AutoPipelineOptions) -> str:
        payload = {
            "track": self._track_signature(track, use_translation=True),
            "provider": self.settings.tts_provider or "melo",
            "voice": options.voice,
            "rate": options.tts_rate,
            "pitch": options.tts_pitch,
            "batch_lines": options.tts_batch_lines,
        }
        return hashlib.sha1(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]

    def _track_signature(self, track: SubtitleTrack, *, use_translation: bool) -> str:
        payload = [
            {
                "start": segment.start_ms,
                "end": segment.end_ms,
                "text": segment.translation if use_translation and segment.translation else segment.text,
            }
            for segment in track.sorted_segments()
        ]
        return hashlib.sha1(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()

    def _json_matches(self, path: Path, expected: dict[str, Any]) -> bool:
        if not path.exists():
            return False
        try:
            actual = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return False
        # Cache định dạng cũ/khác kiểu -> coi như miss thay vì so sánh gây lỗi.
        if not isinstance(actual, dict):
            return False
        return actual == expected

    def _edge_tts_safe_meta(self, expected: dict[str, Any], provider_name: str) -> dict[str, Any]:
        if canonical_provider_id(provider_name) != "edge":
            return {"__provider__": "not-edge-tts"}
        safe_meta = dict(expected)
        safe_meta["batch_lines"] = 1
        return safe_meta

    def _recommended_dub_gain(self, audio: AudioMixConfig, details: dict[str, Any]) -> float:
        current = max(float(audio.dub_audio_volume or 1.0), 1.0)
        peak = details.get("max_volume_db")
        if peak is None:
            return round(current, 2)
        try:
            peak_value = float(peak)
        except (TypeError, ValueError):
            return round(current, 2)
        if peak_value >= -4.0:
            return round(current, 2)
        boost = 10 ** ((-3.0 - peak_value) / 20)
        recommended = min(2.0, max(current, current * boost))
        self._emit_log(
            f"[auto] dub_gain_auto_adjusted current={current:.2f} peak_db={peak_value:.2f} recommended={recommended:.2f}"
        )
        return round(recommended, 2)

    class _SuppressProbeErrors:
        def __enter__(self):
            return None

        def __exit__(self, exc_type, exc, tb):
            if exc is not None:
                logger.info("Probe debug skipped: %s", exc)
            return True

    def _suppress_probe_errors(self):
        return self._SuppressProbeErrors()
