"""TTS/audio stage: synthesise dubbed voice and mix the final audio track."""
from __future__ import annotations

from pathlib import Path

from app.core.auto_translate.artifacts import TtsResult
from app.core.auto_translate.context import PipelineContext
from app.core.output_audio_processor import OutputAudioOptions, OutputAudioProcessor
from app.core.render.ffmpeg_builder import FfmpegCommandBuilder
from app.core.segment_tts_pipeline import SegmentTtsOptions, SegmentTtsPipeline
from app.core.services.tts_service import make_tts_service


class TtsStage:
    def __init__(self, *, tts_pipeline_cls=SegmentTtsPipeline, tts_factory=make_tts_service):
        self._tts_pipeline_cls = tts_pipeline_cls
        self._tts_factory = tts_factory

    def run(
        self,
        ctx: PipelineContext,
        *,
        translated_json: Path,
        tts_dir: Path,
        audio_dir: Path,
        original_audio: Path,
        source_duration: float,
    ) -> TtsResult:
        voice_timeline_json = ""
        full_voice_track = ""
        if str(ctx.config["audio_mode"]) != "subtitles_only":
            tts_service = self.make_tts_service(ctx)
            tts_pipeline = self._tts_pipeline_cls(
                tts_service, ctx.ffmpeg, FfmpegCommandBuilder(ctx.ffmpeg.ffmpeg_path)
            )
            tts_result = tts_pipeline.generate_from_translated_json(
                translated_json,
                tts_dir,
                full_voice_track_path=tts_dir / "full_voice_track.wav",
                options=SegmentTtsOptions(
                    voice=str(ctx.config.get("tts_voice") or "vi-VN-NamMinhNeural"),
                    min_speed=float(ctx.config["tts_speed_min"]),
                    max_speed=float(ctx.config["tts_speed_max"]),
                    min_full_track_duration=source_duration,
                    pad_short_audio=False,
                    smooth_timeline=True,
                    max_early_start_shift=0.75,
                    max_same_cluster_pause=0.18,
                    max_source_gap_to_smooth=0.55,
                    natural_overrun_ratio=1.18,
                    natural_overrun_seconds=0.28,
                    merge_short_adjacent_segments=True,
                    merge_max_gap=0.4,
                    merge_max_duration=3.6,
                    merge_max_chars=100,
                    merge_max_count=2,
                    merge_max_single_duration=1.8,
                    audio_bitrate=str(ctx.config["audio_bitrate"]),
                    reuse_cache=bool(ctx.config.get("tts_reuse_cache")),
                ),
                on_log=ctx.log,
                cancel_event=ctx.cancel_event,
            )
            voice_timeline_json = tts_result.voice_timeline_json
            full_voice_track = tts_result.full_voice_track

        final_audio = audio_dir / "final_audio.aac"
        self.process_final_audio(ctx, original_audio, full_voice_track, final_audio, source_duration)
        return TtsResult(
            voice_timeline_json=voice_timeline_json,
            full_voice_track=full_voice_track,
            final_audio=final_audio,
        )

    def make_tts_service(self, ctx: PipelineContext):
        provider = str(ctx.config.get("tts_provider") or "melo")
        return self._tts_factory(
            provider,
            piper_path=ctx.app_config.piper_path,
            piper_model_path=ctx.app_config.piper_model_path,
            ffmpeg_path=ctx.app_config.ffmpeg_path,
            ffprobe_path=ctx.app_config.ffprobe_path,
            nghitts_enabled=bool(
                provider.strip().lower() in {"nghitts", "nghi-tts", "nghi"} or ctx.app_config.nghitts_enabled
            ),
            nghitts_mode=ctx.app_config.nghitts_mode,
            nghitts_url=ctx.app_config.nghitts_url,
            nghitts_model_dir=ctx.app_config.nghitts_model_dir,
            nghitts_fallback_edge_tts=ctx.app_config.nghitts_fallback_edge_tts,
        )

    def process_final_audio(
        self,
        ctx: PipelineContext,
        original_audio: Path,
        full_voice_track: str,
        final_audio: Path,
        source_duration: float,
    ) -> None:
        mode = str(ctx.config["audio_mode"])
        if mode == "subtitles_only":
            full_voice_track = str(original_audio)
        OutputAudioProcessor(ctx.ffmpeg).process(
            str(original_audio),
            full_voice_track,
            str(final_audio),
            target_duration_seconds=source_duration,
            options=OutputAudioOptions(
                mode=mode,
                ducking_db=float(ctx.config["ducking_db"]),
                original_volume=1.0,
                voice_volume=1.15,
                normalize_loudness=True,
                audio_bitrate=str(ctx.config["audio_bitrate"]),
            ),
            cancel_event=ctx.cancel_event,
            on_log=ctx.log,
        )
