from __future__ import annotations

import logging
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from threading import Event
from typing import Any

from app.core.ai_video_provider import AiVideoProviderRegistry
from app.core.auto_translate_video import AutoTranslateVideoLoop
from app.core.batch_queue import BatchJob
from app.core.config import LOG_DIR, AppConfig
from app.core.downloader import Downloader
from app.core.media_probe import MediaProbe
from app.core.models.errors import AppError, ProviderError, ValidationError, hint_for_error
from app.core.merger import VideoMerger
from app.core.old_subtitle_cleaner import SubtitleCleanOptions
from app.core.recap_cutter import RecapCutter
from app.core.render.ffmpeg_builder import resolve_encoder_for_hardware_accel
from app.core.renderer import FinalRenderOptions, FinalVideoRenderer, RenderProgress
from app.core.services.tts_provider_system import make_tts_runtime_provider
from app.core.stt import SpeechToTextService
from app.core.stt_presets import DEFAULT_STT_PRESET
from app.core.subtitle import SubtitleDocument, SubtitleProcessor, preset_style
from app.core.translation_system import resolve_translation_engine
from app.core.translator import (
    RewriteMode,
    SubtitleTranslator,
    TranslationEngineManager,
    infer_source_language_for_translation,
)
from app.core.tts_text_utils import split_text_chunk
from app.providers.ai_base import AiProviderBase
from app.providers.custom_ai_provider import CustomAiProvider
from app.providers.gemini_provider import GeminiProvider
from app.providers.local_provider import LocalMockProvider
from app.providers.ninerouter_ai_provider import NineRouterAiProvider
from app.providers.openai_provider import OpenAiProvider
from app.providers.tts_custom import CustomTtsProvider
from app.providers.tts_system import Pyttsx3TtsProvider
from app.providers.video_provider_base import VideoGenerationRequest

logger = logging.getLogger("ai_video_factory.workflow_runner")


class WorkflowRunner:
    def __init__(self, config: AppConfig | None = None):
        self.config = config or AppConfig.load()
        self.processor = SubtitleProcessor()

    @staticmethod
    def _friendly_reason(reason: str, exc: object) -> str:
        """Ghép lý do nghiệp vụ với gợi ý khắc phục (nếu nhận diện được lỗi phổ biến)."""
        hint = hint_for_error(exc)
        return f"{reason}. Gợi ý: {hint}" if hint else reason

    def _resolve_encoder(self, settings_value: Any) -> str:
        """Resolve the video encoder from the user setting + hardware-accel config.

        Honors an explicit non-default encoder the user typed in job settings;
        otherwise picks the encoder implied by ``render_hardware_accel`` (auto =
        fastest available, gpu = GPU-preferred, cpu = libx264). The GPU->CPU
        runtime fallback in the renderers still applies afterwards.
        """
        requested = str(settings_value or "").strip()
        return resolve_encoder_for_hardware_accel(
            getattr(self.config, "render_hardware_accel", "auto"),
            self.config.ffmpeg_path,
            requested_encoder=requested,
        )

    def run(
        self,
        job: BatchJob,
        cancel_event: Event,
        pause_event: Event,
        emit: Callable[[dict[str, Any]], None],
    ) -> str:
        context = WorkflowContext(job, self.config, emit)
        return self._run_with_context(job, context, cancel_event, pause_event)

    def _run_with_context(
        self, job: BatchJob, context: WorkflowContext, cancel_event: Event, pause_event: Event
    ) -> str:
        failed = True
        try:
            context.log(f"Bắt đầu workflow {job.workflow_type} cho input: {job.input_path}")
            context.emit({"log_path": str(context.log_path), "step": "starting", "progress": 1})
            self._wait_if_paused(pause_event, cancel_event, context)
            workflow = job.workflow_type
            if workflow == "ai_video_batch":
                output = self._workflow_ai_video(context, cancel_event)
            else:
                input_path = self._prepare_input(job, context, cancel_event)
                if workflow == "srt_only":
                    output = self._workflow_srt_only(input_path, context, cancel_event, pause_event)
                elif workflow == "srt_translate":
                    output = self._workflow_srt_translate(input_path, context, cancel_event, pause_event)
                elif workflow == "srt_translate_tts":
                    output = self._workflow_srt_translate_tts(input_path, context, cancel_event, pause_event)
                elif workflow == "auto_translate_eval":
                    output = self._workflow_auto_translate_eval(input_path, context, cancel_event, pause_event)
                elif workflow == "vietsub_voice_render":
                    output = self._workflow_vietsub_voice_render(input_path, context, cancel_event, pause_event)
                elif workflow == "review_recap":
                    output = self._workflow_review_recap(input_path, context, cancel_event, pause_event)
                elif workflow == "render_with_srt":
                    output = self._workflow_render_with_srt(input_path, context, cancel_event, pause_event)
                elif workflow == "merge_video":
                    output = self._workflow_merge_video(input_path, context, cancel_event)
                else:
                    raise ValidationError(f"Workflow chưa hỗ trợ: {workflow}")
            failed = False
            return output
        finally:
            context.cleanup_temp(failed=failed)

    def _prepare_input(self, job: BatchJob, context: WorkflowContext, cancel_event: Event) -> str:
        self._check_cancel(cancel_event)
        source = job.input_path.strip()
        if source.startswith(("http://", "https://")):
            context.step("import_video", 3, "Tải video từ URL bằng yt-dlp.")
            output_dir = context.output_dir / "downloads"
            try:
                Downloader(self.config.ytdlp_path).download(
                    source,
                    str(output_dir),
                    rights_confirmed=bool(job.settings.get("rights_confirmed")),
                )
            except AppError:
                raise
            except Exception as exc:
                raise ProviderError(
                    "Tải video từ URL thất bại. Kiểm tra link và yt-dlp.",
                    details=str(exc),
                ) from exc
            candidates = sorted(output_dir.glob("*"), key=lambda path: path.stat().st_mtime, reverse=True)
            video = next((path for path in candidates if path.suffix.lower() in VIDEO_EXTENSIONS), None)
            if not video:
                raise ProviderError(
                    "Tải xong nhưng không tìm thấy file video hợp lệ.",
                    details=f"yt-dlp đã chạy nhưng không có file video trong {output_dir}",
                )
            context.log(f"Đã tải video: {video}")
            return str(video)
        if not Path(source).exists():
            raise ValidationError(
                "Không tìm thấy video đầu vào.",
                details=f"Đường dẫn không tồn tại: {source}",
            )
        return source

    def _workflow_srt_only(
        self, input_path: str, context: WorkflowContext, cancel_event: Event, pause_event: Event
    ) -> str:
        document = self._create_srt(input_path, context, cancel_event, pause_event)
        srt_path = context.output_dir / f"{context.safe_name}_transcript.srt"
        self.processor.write_srt(document, str(srt_path))
        context.step("done", 100, f"Đã tạo SRT: {srt_path}")
        return str(srt_path)

    def _workflow_srt_translate(
        self, input_path: str, context: WorkflowContext, cancel_event: Event, pause_event: Event
    ) -> str:
        document = self._create_srt(input_path, context, cancel_event, pause_event)
        translated = self._translate(document, context, cancel_event, pause_event, base_progress=55)
        srt_path = context.output_dir / f"{context.safe_name}_translated.srt"
        ass_path = context.output_dir / f"{context.safe_name}_translated.ass"
        self.processor.write_srt(translated, str(srt_path), use_translation=True)
        self.processor.write_ass(translated, str(ass_path), use_translation=True)
        context.step("done", 100, f"Đã tạo SRT dịch: {srt_path}")
        return str(srt_path)

    def _workflow_srt_translate_tts(
        self, input_path: str, context: WorkflowContext, cancel_event: Event, pause_event: Event
    ) -> str:
        document = self._create_srt(input_path, context, cancel_event, pause_event)
        translated = self._translate(document, context, cancel_event, pause_event, base_progress=45)
        self.processor.write_srt(
            translated, str(context.output_dir / f"{context.safe_name}_translated.srt"), use_translation=True
        )
        script = "\n".join(
            (line.translation or line.text).replace("\n", " ").strip()
            for line in translated.lines
            if (line.translation or line.text).strip()
        )
        voice_path = self._synthesize_tts(script, context, cancel_event, pause_event, base_progress=72)
        context.step("done", 100, f"Đã tạo voice: {voice_path}")
        return voice_path

    def _workflow_vietsub_voice_render(
        self, input_path: str, context: WorkflowContext, cancel_event: Event, pause_event: Event
    ) -> str:
        document = self._create_srt(input_path, context, cancel_event, pause_event)
        translated = self._translate(document, context, cancel_event, pause_event, base_progress=35)
        ass_path = context.output_dir / f"{context.safe_name}_translated.ass"
        info = MediaProbe(self.config.ffprobe_path).probe(input_path)
        self.processor.write_ass(
            translated,
            str(ass_path),
            use_translation=True,
            video_width=int(info.width or 1920),
            video_height=int(info.height or 1080),
        )
        script = "\n".join(
            (line.translation or line.text).replace("\n", " ").strip()
            for line in translated.lines
            if (line.translation or line.text).strip()
        )
        voice_path = self._synthesize_tts(script, context, cancel_event, pause_event, base_progress=58)
        return self._render(
            input_path,
            context,
            cancel_event,
            pause_event,
            subtitle_path=str(ass_path),
            voice_path=voice_path,
            base_progress=78,
        )

    def _workflow_auto_translate_eval(
        self, input_path: str, context: WorkflowContext, cancel_event: Event, pause_event: Event
    ) -> str:
        self._check_cancel(cancel_event)
        self._wait_if_paused(pause_event, cancel_event, context)
        context.step("auto_translate_eval", 4, "Bắt đầu workflow full auto đa ngôn ngữ theo từng video.")
        voice_choice = str(context.settings.get("voice") or self.config.default_voice_preset or "").strip()
        provider_hint, raw_voice = _split_tts_voice_choice(voice_choice)
        default_tts_provider = str(self.config.tts_provider or ("nghitts" if self.config.nghitts_enabled else "melo"))
        tts_provider = provider_hint or default_tts_provider
        loop = AutoTranslateVideoLoop(
            input_video=input_path,
            output_dir=context.output_dir,
            max_rounds=int(context.settings.get("max_rounds") or 4),
            auto_improve=bool(context.settings.get("auto_improve", True)),
            config={
                "target_language": str(context.settings.get("target_language") or "vi"),
                "source_language": str(
                    context.settings.get("source_language") or context.settings.get("language") or ""
                ),
                "asr_model": str(
                    context.settings.get("whisper_model") or self.config.whisper_model or DEFAULT_STT_PRESET
                ),
                "asr_device": "cpu",
                "tts_provider": tts_provider,
                "tts_voice": raw_voice or self.config.default_voice_preset,
                "audio_mode": str(context.settings.get("audio_mode") or "ducking_mix"),
                "render_preset": str(context.settings.get("ffmpeg_preset") or "medium"),
                "render_encoder": self._resolve_encoder(context.settings.get("encoder")),
                "render_crf": int(context.settings.get("crf") or 20),
                "reuse_asr_transcript_cache": True,
                "tts_reuse_cache": True,
            },
            ffmpeg_path=self.config.ffmpeg_path,
            ffprobe_path=self.config.ffprobe_path,
            on_log=context.log,
        )
        result = loop.run()
        context.step(
            "done",
            100,
            f"Hoàn tất full auto: {result.final_video} | score={result.best_score:.2f} | report={result.report_json}",
        )
        return result.final_video

    def _workflow_review_recap(
        self, input_path: str, context: WorkflowContext, cancel_event: Event, pause_event: Event
    ) -> str:
        document = self._load_or_create_document(input_path, context, cancel_event, pause_event)
        cutter = RecapCutter(provider=self._build_ai_provider(), ffmpeg_path=self.config.ffmpeg_path)
        chunks = cutter.chunk_document(document, chunk_minutes=int(context.settings.get("chunk_minutes", 5) or 5))
        context.step("recap_ai", 45, f"Chia transcript thành {len(chunks)} chunk và gửi AI.")
        result = cutter.summarize_chunks(
            chunks,
            mode=str(context.settings.get("recap_mode") or "Review phim"),
            include_cta=bool(context.settings.get("include_cta", True)),
            target_minutes=int(context.settings.get("target_minutes", 4) or 4),
            on_log=context.log,
        )
        segments = result.segments or cutter.propose_segments_from_chunks(chunks)
        output_path = context.output_dir / f"{context.safe_name}_recap.mp4"
        context.step("cut_recap", 72, f"Cắt {len(segments)} segment recap.")
        cutter.cut_and_merge(
            input_path,
            str(output_path),
            segments,
            work_dir=str(context.output_dir / "segments"),
            copy_first=True,
            encoder=self._resolve_encoder(context.settings.get("encoder")),
            crf=int(context.settings.get("crf", 24) or 24),
            cancel_event=cancel_event,
            on_log=context.log,
        )
        if result.script:
            script_path = context.output_dir / f"{context.safe_name}_recap_script.txt"
            script_path.write_text(result.script, encoding="utf-8")
        context.step("done", 100, f"Đã render recap: {output_path}")
        return str(output_path)

    def _workflow_render_with_srt(
        self, input_path: str, context: WorkflowContext, cancel_event: Event, pause_event: Event
    ) -> str:
        subtitle_path = self._resolve_subtitle_path(input_path, context)
        return self._render(
            input_path,
            context,
            cancel_event,
            pause_event,
            subtitle_path=subtitle_path,
            voice_path=str(context.settings.get("voice_path") or ""),
            base_progress=20,
        )

    def _workflow_merge_video(self, input_path: str, context: WorkflowContext, cancel_event: Event) -> str:
        del cancel_event
        paths = [str(path) for path in context.settings.get("merge_paths") or [] if str(path).strip()]
        source = Path(input_path)
        if source.is_dir():
            paths = [str(path) for path in sorted(source.iterdir()) if path.suffix.lower() in VIDEO_EXTENSIONS]
        elif source.is_file() and not paths:
            paths = [str(source)]
        if len(paths) < 2:
            raise ValidationError(
                "Workflow merge cần ít nhất 2 video. Hãy thêm folder video hoặc cấu hình merge_paths."
            )
        output_path = context.output_dir / f"{context.safe_name}_merged.mp4"
        context.step("merge_video", 20, f"Ghép {len(paths)} video bằng FFmpeg.")
        VideoMerger(self.config.ffmpeg_path).merge(
            paths, str(output_path), reencode=bool(context.settings.get("merge_reencode")), on_log=context.log
        )
        context.step("done", 100, f"Đã merge video: {output_path}")
        return str(output_path)

    def _workflow_ai_video(self, context: WorkflowContext, cancel_event: Event) -> str:
        self._check_cancel(cancel_event)
        prompt = str(context.settings.get("prompt") or context.input_path)
        if Path(context.input_path).exists() and Path(context.input_path).is_file():
            prompt = Path(context.input_path).read_text(encoding="utf-8-sig")
        output_dir = context.output_dir / "ai_video"
        context.step("ai_video", 20, "Gửi job tới AI video provider đã cấu hình.")
        result = AiVideoProviderRegistry(self.config).generate(
            self.config.video_provider,
            VideoGenerationRequest(
                prompt=prompt,
                output_dir=str(output_dir),
                ratio=str(context.settings.get("ratio") or "16:9"),
                duration_seconds=int(context.settings.get("duration_seconds", 6) or 6),
                negative_prompt=str(context.settings.get("negative_prompt") or ""),
            ),
        )
        if result.status not in {"done", "manual_required"}:
            raise ProviderError(
                result.message or f"AI video provider trả trạng thái không mong đợi: {result.status}",
                details=f"status={result.status}",
            )
        output = result.output_paths[0] if result.output_paths else str(output_dir)
        context.step("done", 100, f"AI video output: {output}")
        return output

    def _create_srt(
        self, input_path: str, context: WorkflowContext, cancel_event: Event, pause_event: Event
    ) -> SubtitleDocument:
        self._check_cancel(cancel_event)
        self._wait_if_paused(pause_event, cancel_event, context)
        existing = self._matching_subtitle(input_path)
        if existing and bool(context.settings.get("reuse_existing_srt", False)):
            context.step("read_srt", 12, f"Dùng SRT có sẵn: {existing}")
            return self.processor.load(str(existing))
        try:
            MediaProbe(self.config.ffprobe_path).probe_video(input_path, require_audio=True)
        except AppError:
            raise
        except Exception as exc:
            raise ValidationError(
                "Video không hợp lệ cho bước nhận diện lời nói (thiếu audio hoặc file hỏng).",
                details=str(exc),
            ) from exc
        audio_path = context.temp_dir / f"{context.safe_name}.wav"
        context.step("stt_extract_audio", 8, "Trích audio từ video bằng FFmpeg.")
        try:
            document = SpeechToTextService(
                model_name=str(context.settings.get("whisper_model") or self.config.whisper_model or DEFAULT_STT_PRESET)
            ).transcribe_video(
                input_path,
                str(audio_path),
                ffmpeg_path=self.config.ffmpeg_path,
                language=context.settings.get("language"),
                transcript_segments_output_path=context.output_dir / "transcript_segments.json",
                on_log=context.log,
                on_progress=lambda value: context.emit({"step": "stt", "progress": 8 + int(value * 0.42)}),
                cancel_event=cancel_event,
                pause_event=pause_event,
            )
        except AppError:
            raise
        except Exception as exc:
            raise ProviderError(
                self._friendly_reason("Nhận diện lời nói (STT) thất bại", exc),
                details=str(exc),
            ) from exc
        document = self.processor.split_long_lines(self.processor.clean_timing(document))
        context.step("write_srt", 52, f"STT hoàn tất: {len(document.lines)} dòng.")
        return document

    def _load_or_create_document(
        self, input_path: str, context: WorkflowContext, cancel_event: Event, pause_event: Event
    ) -> SubtitleDocument:
        subtitle_path = context.settings.get("subtitle_path") or self._matching_subtitle(input_path)
        if subtitle_path and Path(subtitle_path).exists():
            context.step("read_srt", 10, f"Đọc transcript/SRT: {subtitle_path}")
            return self.processor.load(str(subtitle_path))
        return self._create_srt(input_path, context, cancel_event, pause_event)

    def _translate(
        self,
        document: SubtitleDocument,
        context: WorkflowContext,
        cancel_event: Event,
        pause_event: Event,
        *,
        base_progress: int,
    ) -> SubtitleDocument:
        self._check_cancel(cancel_event)
        self._wait_if_paused(pause_event, cancel_event, context)
        engine = resolve_translation_engine(
            self.config,
            str(context.settings.get("translation_engine") or self.config.translation_default_engine or "auto"),
        )
        context.step("translate", base_progress, f"Dịch phụ đề bằng Translation Engine Manager ({engine}).")
        target_language = str(context.settings.get("target_language") or "Vietnamese")
        source_language = infer_source_language_for_translation(
            document,
            target_language,
            str(context.settings.get("source_language") or context.settings.get("language") or ""),
        )
        chunk_size = int(context.settings.get("translation_chunk_size") or self.config.translation_chunk_size or 35)
        provider = TranslationEngineManager(self.config, engine)

        def _progress(progress_or_chunk: Any, total_chunks: int | None = None) -> None:
            if hasattr(progress_or_chunk, "chunk"):
                progress = progress_or_chunk
                chunk = int(getattr(progress, "chunk", 0) or 0)
                total = int(getattr(progress, "total_chunks", 0) or 0)
                done = int(getattr(progress, "done", 0) or 0)
                total_lines = int(getattr(progress, "total", len(document.lines)) or len(document.lines))
                speed = float(getattr(progress, "lines_per_minute", 0.0) or 0.0)
            else:
                chunk = int(progress_or_chunk or 0)
                total = int(total_chunks or 0)
                done = min(len(document.lines), chunk * chunk_size)
                total_lines = len(document.lines)
                speed = 0.0
            percent = base_progress + int((chunk / max(total, 1)) * 22)
            message = f"Dịch chunk {chunk}/{total}, {done}/{total_lines} dòng"
            if speed > 0:
                message += f", {speed:.1f} dòng/phút"
            context.emit({"step": "translate", "progress": min(percent, 95), "message": message})

        try:
            translated = SubtitleTranslator(
                provider, chunk_size=chunk_size, resume_enabled=True, max_retries=3
            ).translate(
                document,
                target_language=target_language,
                source_language=source_language,
                mode=RewriteMode.NATURAL,
                length_policy=str(context.settings.get("length_policy") or "Giữ độ dài vừa phải"),
                on_log=context.log,
                on_progress=_progress,
                should_cancel=cancel_event.is_set,
                wait_if_paused=lambda: self._wait_if_paused(pause_event, cancel_event, context),
            )
        except AppError:
            raise
        except Exception as exc:
            raise ProviderError(
                self._friendly_reason(f"Dịch phụ đề thất bại bằng {engine}", exc),
                details=str(exc),
            ) from exc
        active_provider = provider.last_provider_name or provider.name
        context.step(
            "translate_done",
            min(base_progress + 22, 95),
            f"Dịch xong {len(translated.lines)} dòng bằng {active_provider}.",
        )
        return translated

    def _synthesize_tts(
        self, script: str, context: WorkflowContext, cancel_event: Event, pause_event: Event, *, base_progress: int
    ) -> str:
        self._check_cancel(cancel_event)
        self._wait_if_paused(pause_event, cancel_event, context)
        if not script.strip():
            raise ValidationError("Không có nội dung để tạo giọng đọc (script rỗng).")
        context.step("tts", base_progress, "Tạo voice-over bằng TTS provider.")
        voice_path = context.output_dir / f"{context.safe_name}_voice.mp3"
        voice_choice = str(context.settings.get("voice") or self.config.default_voice_preset)
        provider = self._build_tts_provider(voice_choice)
        resolved_voice = _raw_tts_voice(voice_choice, self.config.default_voice_preset)
        chunks = _split_text_chunks(script, max_chars=int(context.settings.get("tts_chunk_chars", 3600) or 3600))
        try:
            if len(chunks) == 1:
                provider.synthesize(
                    chunks[0],
                    str(voice_path),
                    voice=resolved_voice,
                    rate=str(context.settings.get("tts_rate") or "+12%"),
                    pitch=str(context.settings.get("tts_pitch") or "+4Hz"),
                )
            else:
                chunk_paths: list[Path] = []
                for index, chunk in enumerate(chunks, start=1):
                    self._check_cancel(cancel_event)
                    part = context.output_dir / "tts_chunks" / f"chunk_{index:04d}.mp3"
                    provider.synthesize(
                        chunk,
                        str(part),
                        voice=resolved_voice,
                        rate=str(context.settings.get("tts_rate") or "+12%"),
                        pitch=str(context.settings.get("tts_pitch") or "+4Hz"),
                    )
                    chunk_paths.append(part)
                    context.emit(
                        {
                            "step": "tts",
                            "progress": base_progress + int(index / len(chunks) * 14),
                            "message": f"TTS chunk {index}/{len(chunks)}",
                        }
                    )
                _concat_audio(self.config.ffmpeg_path, chunk_paths, voice_path, context.log)
        except AppError:
            raise
        except Exception as exc:
            raise ProviderError(
                self._friendly_reason("Tạo giọng đọc (TTS) thất bại", exc),
                details=str(exc),
            ) from exc
        context.step("tts_done", min(base_progress + 16, 96), f"Đã tạo voice: {voice_path}")
        return str(voice_path)

    def _render(
        self,
        input_path: str,
        context: WorkflowContext,
        cancel_event: Event,
        pause_event: Event,
        *,
        subtitle_path: str = "",
        voice_path: str = "",
        base_progress: int,
    ) -> str:
        self._check_cancel(cancel_event)
        self._wait_if_paused(pause_event, cancel_event, context)
        try:
            info = MediaProbe(self.config.ffprobe_path).probe(input_path)
            voice_duration = MediaProbe(self.config.ffprobe_path).probe(voice_path).duration if voice_path else 0.0
        except AppError:
            raise
        except Exception as exc:
            raise ValidationError(
                self._friendly_reason("Không đọc được thông tin video/âm thanh để render", exc),
                details=str(exc),
            ) from exc
        output_path = context.output_dir / f"{context.safe_name}_final.mp4"
        context.step("render", base_progress, f"Render MP4 bằng FFmpeg: {output_path}")
        clean_options = _clean_options_from_settings(context.settings)
        resolved_encoder = self._resolve_encoder(context.settings.get("encoder"))
        context.log(
            f"Render encoder: {resolved_encoder} "
            f"(hardware_accel={getattr(self.config, 'render_hardware_accel', 'auto')}). "
            "Tự fallback libx264 nếu GPU lỗi."
        )
        options = FinalRenderOptions(
            ratio=str(context.settings.get("ratio") or "source"),
            resolution=str(context.settings.get("resolution") or "source"),
            fps=int(context.settings.get("fps") or 0),
            encoder=resolved_encoder,
            crf=int(context.settings.get("crf") or 22),
            ffmpeg_preset=str(context.settings.get("ffmpeg_preset") or "medium"),
            source_audio_mode=str(context.settings.get("source_audio_mode") or ("mix" if voice_path else "keep")),
            source_audio_volume=float(context.settings.get("source_audio_volume", 0.25) or 0.25),
            use_voice=bool(voice_path),
            freeze_if_voice_longer=bool(context.settings.get("freeze_if_voice_longer", True)),
            pad_voice_silence=True,
            burn_subtitle=bool(subtitle_path),
            subtitle_path=subtitle_path,
            blur_enabled=bool(context.settings.get("blur_enabled", False)),
            clean_options=clean_options,
            source_width=int(info.width or 0),
            source_height=int(info.height or 0),
            source_duration=float(info.duration or 0.0),
            voice_duration=float(voice_duration or 0.0),
            has_source_audio=bool(info.has_audio),
        )
        try:
            FinalVideoRenderer(self.config.ffmpeg_path).render(
                input_path,
                str(output_path),
                voice_path=voice_path,
                options=options,
                cancel_event=cancel_event,
                on_log=context.log,
                on_progress=lambda progress: self._render_progress(context, progress, base_progress),
            )
        except AppError:
            raise
        except Exception as exc:
            raise ProviderError(
                self._friendly_reason("Render video (FFmpeg) thất bại", exc),
                details=str(exc),
            ) from exc
        context.step("done", 100, f"Render hoàn tất: {output_path}")
        return str(output_path)
    def _render_progress(self, context: WorkflowContext, progress: RenderProgress, base_progress: int) -> None:
        value = min(99, base_progress + int(progress.percent * ((100 - base_progress) / 100)))
        context.emit({"step": "render", "progress": value, "message": progress.message})

    def _resolve_subtitle_path(self, input_path: str, context: WorkflowContext) -> str:
        subtitle_path = context.settings.get("subtitle_path") or self._matching_subtitle(input_path)
        if not subtitle_path or not Path(subtitle_path).exists():
            raise ValidationError(
                "Workflow Render từ video + SRT cần subtitle_path hoặc file .srt/.ass cùng tên video."
            )
        if Path(subtitle_path).suffix.lower() in {".ass", ".ssa"}:
            return str(subtitle_path)
        document = self.processor.load_srt(str(subtitle_path))
        info = MediaProbe(self.config.ffprobe_path).probe(input_path)
        ass_path = context.output_dir / f"{context.safe_name}_render.ass"
        self.processor.write_ass(
            document,
            str(ass_path),
            style=preset_style("YouTube Review"),
            video_width=int(info.width or 1920),
            video_height=int(info.height or 1080),
        )
        return str(ass_path)

    def _matching_subtitle(self, input_path: str) -> Path | None:
        source = Path(input_path)
        for suffix in (".srt", ".ass", ".ssa"):
            candidate = source.with_suffix(suffix)
            if candidate.exists():
                return candidate
        return None

    def _build_ai_provider(self) -> AiProviderBase:
        provider_name = (self.config.ai_provider or "local").strip().lower()
        if provider_name == "custom":
            return CustomAiProvider(self.config.custom_ai_endpoint, self.config.secrets.custom_ai_api_key)
        if provider_name == "ai_9router":
            return NineRouterAiProvider(
                self.config.secrets.openai_compatible_api_key,
                base_url=self.config.ninerouter_base_url,
                model=self.config.ninerouter_model,
            )
        if provider_name == "gemini":
            return GeminiProvider(self.config.secrets.gemini_api_key)
        if provider_name == "openai":
            return OpenAiProvider(self.config.secrets.openai_api_key)
        return LocalMockProvider()

    def _build_tts_provider(self, voice_choice: str = ""):
        source, raw_voice = _split_tts_voice_choice(voice_choice)
        if source in {"melo", "piper", "nghitts", "edge", "fpt", "elevenlabs"}:
            return make_tts_runtime_provider(
                source,
                piper_path=self.config.piper_path,
                piper_model_path=raw_voice if source == "piper" and raw_voice else self.config.piper_model_path,
                ffmpeg_path=self.config.ffmpeg_path,
                ffprobe_path=self.config.ffprobe_path,
                nghitts_enabled=self.config.nghitts_enabled,
                nghitts_mode=self.config.nghitts_mode,
                nghitts_url=self.config.nghitts_url,
                nghitts_model_dir=self.config.nghitts_model_dir,
                nghitts_fallback_edge_tts=self.config.nghitts_fallback_edge_tts,
            )
        if source == "system":
            return Pyttsx3TtsProvider()
        if source == "custom":
            return CustomTtsProvider(self.config.custom_ai_endpoint, self.config.secrets.custom_ai_api_key)

        provider = (self.config.tts_provider or "melo").lower()
        if provider in {"melo", "melotts", "piper", "nghitts", "edge", "edge-tts", "fpt", "fpt-ai", "elevenlabs"}:
            return make_tts_runtime_provider(
                provider,
                piper_path=self.config.piper_path,
                piper_model_path=self.config.piper_model_path,
                ffmpeg_path=self.config.ffmpeg_path,
                ffprobe_path=self.config.ffprobe_path,
                nghitts_enabled=self.config.nghitts_enabled,
                nghitts_mode=self.config.nghitts_mode,
                nghitts_url=self.config.nghitts_url,
                nghitts_model_dir=self.config.nghitts_model_dir,
                nghitts_fallback_edge_tts=self.config.nghitts_fallback_edge_tts,
            )
        if provider == "custom":
            return CustomTtsProvider(self.config.custom_ai_endpoint, self.config.secrets.custom_ai_api_key)
        if provider in {"system", "pyttsx3"}:
            return Pyttsx3TtsProvider()
        return make_tts_runtime_provider(
            "melo",
            piper_path=self.config.piper_path,
            piper_model_path=self.config.piper_model_path,
            ffmpeg_path=self.config.ffmpeg_path,
            ffprobe_path=self.config.ffprobe_path,
            nghitts_enabled=self.config.nghitts_enabled,
            nghitts_mode=self.config.nghitts_mode,
            nghitts_url=self.config.nghitts_url,
            nghitts_model_dir=self.config.nghitts_model_dir,
            nghitts_fallback_edge_tts=self.config.nghitts_fallback_edge_tts,
        )

    def _wait_if_paused(self, pause_event: Event, cancel_event: Event, context: WorkflowContext) -> None:
        while pause_event.is_set():
            self._check_cancel(cancel_event)
            context.emit({"step": "paused", "message": "Job đang tạm dừng."})
            time.sleep(0.25)

    def _check_cancel(self, cancel_event: Event) -> None:
        if cancel_event.is_set():
            raise RuntimeError("Job bị hủy.")


class WorkflowContext:
    def __init__(self, job: BatchJob, config: AppConfig, emit: Callable[[dict[str, Any]], None]):
        self.job = job
        self.config = config
        self.emit = emit
        self.settings = dict(job.settings)
        self.input_path = job.input_path
        self.safe_name = _safe_name(Path(job.input_path).stem or job.job_id)
        self.output_dir = Path(config.output_dir) / "batch" / self.safe_name / job.job_id
        self.temp_dir = Path(config.temp_dir) / "batch" / job.job_id
        self.log_path = LOG_DIR / "batch" / f"{job.job_id}.log"
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

    def step(self, step: str, progress: int, message: str) -> None:
        self.log(message)
        self.emit({"step": step, "progress": progress, "message": message, "log_path": str(self.log_path)})

    def log(self, message: str) -> None:
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} | {message}"
        with self.log_path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
        self.emit({"message": message, "log_path": str(self.log_path)})

    def cleanup_temp(self, *, failed: bool = False) -> None:
        cleanup_enabled = bool(self.settings.get("cleanup_temp", True))
        keep_failed_temp = bool(self.settings.get("keep_temp_on_error", False))
        if not cleanup_enabled or (failed and keep_failed_temp):
            return
        try:
            if self.temp_dir.exists():
                shutil.rmtree(self.temp_dir)
                self.log(f"Đã dọn temp job: {self.temp_dir}")
        except OSError as exc:
            # Dọn temp là best-effort: lỗi filesystem (file đang mở, quyền truy cập)
            # không nên làm hỏng kết quả job; chỉ ghi log để debug.
            self.log(f"Không dọn được temp job {self.temp_dir}: {exc}")


VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}


def _clean_options_from_settings(settings: dict[str, Any]) -> SubtitleCleanOptions | None:
    if not settings.get("blur_enabled"):
        return None
    blur = settings.get("blur") or {}
    return SubtitleCleanOptions(
        x=int(blur.get("x", settings.get("blur_x", 0)) or 0),
        y=int(blur.get("y", settings.get("blur_y", 850)) or 850),
        width=int(blur.get("width", settings.get("blur_w", 1920)) or 1920),
        height=int(blur.get("height", settings.get("blur_h", 230)) or 230),
        blur_enabled=True,
        blur_strength=int(blur.get("strength", settings.get("blur_strength", 12)) or 12),
        box_enabled=bool(blur.get("box_enabled", settings.get("box_enabled", False))),
        box_opacity=int(blur.get("box_opacity", settings.get("box_opacity", 78)) or 78),
        crop_enabled=bool(blur.get("crop_enabled", settings.get("crop_enabled", False))),
    )


def _split_tts_voice_choice(choice: str) -> tuple[str, str]:
    value = (choice or "").strip()
    for prefix in ("melo", "piper", "edge", "fpt", "elevenlabs", "system", "custom"):
        marker = f"{prefix}:"
        if value.lower().startswith(marker):
            return prefix, value[len(marker) :].strip()
    if value.count("-") >= 2 and value.endswith("Neural"):
        return "edge", value
    return "", value


def _raw_tts_voice(choice: str, fallback: str) -> str:
    _source, raw = _split_tts_voice_choice(choice)
    return raw.strip() or fallback


def _split_text_chunks(text: str, max_chars: int = 3600) -> list[str]:
    # Delegates to the shared splitter; keeps the non-empty fallback this caller relies on.
    return split_text_chunk(text, max_chars) or [text.strip()]


def _concat_audio(ffmpeg_path: str, paths: list[Path], output_path: Path, log: Callable[[str], None]) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    concat_path = output_path.with_suffix(".concat.txt")
    concat_path.write_text("\n".join(f"file '{path.resolve().as_posix()}'" for path in paths), encoding="utf-8")
    import subprocess

    command = [
        ffmpeg_path,
        "-y",
        "-hide_banner",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(concat_path),
        "-c",
        "copy",
        str(output_path),
    ]
    completed = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if completed.stderr:
        for line in completed.stderr.splitlines():
            if "time=" in line or "error" in line.lower() or "invalid" in line.lower():
                log(f"FFmpeg audio: {line}")
    if completed.returncode != 0:
        raise AppError(
            "Ghép các đoạn audio TTS thất bại (FFmpeg). Gợi ý: kiểm tra FFmpeg và các file audio đầu vào.",
            details=completed.stderr[-1600:] or "FFmpeg concat audio thất bại.",
        )


def _safe_name(value: str) -> str:
    safe = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in value).strip("_")
    return safe or "batch"
