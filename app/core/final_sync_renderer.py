from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from typing import Any, Literal

from app.core.models.errors import ValidationError
from app.core.render.ffmpeg_builder import escape_filter_path, format_command, video_encoder_quality_args
from app.core.services.ffmpeg_service import FfmpegService
from app.core.translated_segments import (
    TranslationTimingConfig,
    _ascii_fold,
    _repair_semantic_translation,
    _semantic_gate_issue,
)
from app.core.translated_segments import (
    _clean_text as _clean_translation_text,
)

LogCallback = Callable[[str], None]
IssueSeverity = Literal["warning", "error"]
FinalRenderPreset = Literal["fast", "balanced", "quality"]


PRESET_SETTINGS: dict[FinalRenderPreset, tuple[str, int]] = {
    "fast": ("veryfast", 23),
    "balanced": ("medium", 20),
    "quality": ("slow", 18),
}


@dataclass(slots=True)
class FinalSyncIssue:
    severity: IssueSeverity
    code: str
    message: str
    segment_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class FinalSyncCheckOptions:
    voice_duration_tolerance: float = 0.12
    duration_tolerance: float = 0.3
    require_voice_segments: bool = True
    require_subtitle_segments: bool = True
    require_text_removed: bool = True
    require_final_audio: bool = True
    subtitle_min_overlap: float = 0.05

    def normalized(self) -> FinalSyncCheckOptions:
        return FinalSyncCheckOptions(
            voice_duration_tolerance=max(0.0, min(2.0, float(self.voice_duration_tolerance or 0.12))),
            duration_tolerance=max(0.05, min(5.0, float(self.duration_tolerance or 0.3))),
            require_voice_segments=bool(self.require_voice_segments),
            require_subtitle_segments=bool(self.require_subtitle_segments),
            require_text_removed=bool(self.require_text_removed),
            require_final_audio=bool(self.require_final_audio),
            subtitle_min_overlap=max(0.0, min(1.0, float(self.subtitle_min_overlap or 0.05))),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self.normalized())


@dataclass(slots=True)
class FinalRenderOptions:
    preset: str = "balanced"
    encoder: str = "libx264"
    audio_bitrate: str = "192k"
    crf: int | None = None
    stop_on_critical: bool = False
    duration_tolerance: float = 0.3

    def normalized(self) -> FinalRenderOptions:
        preset = normalize_final_preset(self.preset)
        default_preset, default_crf = PRESET_SETTINGS[preset]
        crf = default_crf if self.crf is None else int(self.crf)
        return FinalRenderOptions(
            preset=preset,
            encoder=str(self.encoder or "libx264").strip() or "libx264",
            audio_bitrate=str(self.audio_bitrate or "192k").strip() or "192k",
            crf=max(0, min(51, crf)),
            stop_on_critical=bool(self.stop_on_critical),
            duration_tolerance=max(0.05, min(5.0, float(self.duration_tolerance or 0.3))),
        )

    @property
    def ffmpeg_preset(self) -> str:
        return PRESET_SETTINGS[normalize_final_preset(self.preset)][0]

    def to_dict(self) -> dict[str, Any]:
        normalized = self.normalized()
        data = asdict(normalized)
        data["ffmpeg_preset"] = normalized.ffmpeg_preset
        return data


@dataclass(slots=True)
class FinalSyncReport:
    generated_at: str
    source_video: str
    processed_video: str
    final_audio: str
    subtitle_ass: str
    subtitle_srt: str
    transcript_segments_json: str
    translated_segments_json: str
    voice_timeline_json: str
    text_region_timeline_json: str
    counts: dict[str, int] = field(default_factory=dict)
    missing_voice_segment_ids: list[str] = field(default_factory=list)
    missing_subtitle_segment_ids: list[str] = field(default_factory=list)
    voice_longer_segment_ids: list[str] = field(default_factory=list)
    unremoved_text_region_count: int = 0
    issues: list[FinalSyncIssue] = field(default_factory=list)
    semantic_qa: list[dict[str, Any]] = field(default_factory=list)
    can_render: bool = True
    report_json_path: str = ""
    report_txt_path: str = ""
    render_preset: str = ""
    command: list[str] = field(default_factory=list)
    post_render: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "source_video": self.source_video,
            "processed_video": self.processed_video,
            "final_audio": self.final_audio,
            "subtitle_ass": self.subtitle_ass,
            "subtitle_srt": self.subtitle_srt,
            "transcript_segments_json": self.transcript_segments_json,
            "translated_segments_json": self.translated_segments_json,
            "voice_timeline_json": self.voice_timeline_json,
            "text_region_timeline_json": self.text_region_timeline_json,
            "counts": dict(self.counts),
            "missing_voice_segment_ids": list(self.missing_voice_segment_ids),
            "missing_subtitle_segment_ids": list(self.missing_subtitle_segment_ids),
            "voice_longer_segment_ids": list(self.voice_longer_segment_ids),
            "unremoved_text_region_count": int(self.unremoved_text_region_count),
            "issues": [issue.to_dict() for issue in self.issues],
            "semantic_qa": list(self.semantic_qa),
            "critical_error_count": self.critical_error_count,
            "warning_count": self.warning_count,
            "can_render": bool(self.can_render),
            "report_json_path": self.report_json_path,
            "report_txt_path": self.report_txt_path,
            "render_preset": self.render_preset,
            "command": list(self.command),
            "post_render": dict(self.post_render),
        }

    @property
    def critical_error_count(self) -> int:
        return sum(1 for issue in self.issues if issue.severity == "error")

    @property
    def warning_count(self) -> int:
        return sum(1 for issue in self.issues if issue.severity == "warning")


@dataclass(slots=True)
class FinalRenderResult:
    output_path: str
    command: list[str]
    exit_code: int
    report_json_path: str
    report_txt_path: str
    duration_match: bool | None
    report: FinalSyncReport

    def to_dict(self) -> dict[str, Any]:
        return {
            "output_path": self.output_path,
            "command": list(self.command),
            "exit_code": int(self.exit_code),
            "report_json_path": self.report_json_path,
            "report_txt_path": self.report_txt_path,
            "duration_match": self.duration_match,
            "report": self.report.to_dict(),
        }


class FinalSyncRenderer:
    def __init__(self, ffmpeg: FfmpegService | None = None):
        self.ffmpeg = ffmpeg or FfmpegService()

    def check_before_render(
        self,
        *,
        source_video: str,
        processed_video: str,
        final_audio: str = "",
        subtitle_ass: str = "",
        subtitle_srt: str = "",
        transcript_segments_json: str = "",
        translated_segments_json: str = "",
        voice_timeline_json: str = "",
        text_region_timeline_json: str = "",
        text_removal_report_json: str = "",
        text_removal_configured: bool = False,
        output_dir: str | Path,
        options: FinalSyncCheckOptions | None = None,
        on_log: LogCallback | None = None,
    ) -> FinalSyncReport:
        opts = (options or FinalSyncCheckOptions()).normalized()
        report = FinalSyncReport(
            generated_at=datetime.now(UTC).isoformat(),
            source_video=str(source_video or ""),
            processed_video=str(processed_video or source_video or ""),
            final_audio=str(final_audio or ""),
            subtitle_ass=str(subtitle_ass or ""),
            subtitle_srt=str(subtitle_srt or ""),
            transcript_segments_json=str(transcript_segments_json or ""),
            translated_segments_json=str(translated_segments_json or ""),
            voice_timeline_json=str(voice_timeline_json or ""),
            text_region_timeline_json=str(text_region_timeline_json or ""),
        )

        transcript_segments = _load_json_segments(transcript_segments_json)
        translated_segments = _load_json_segments(translated_segments_json)
        translated_ok = [item for item in translated_segments if _segment_status(item) == "ok"]
        voice_segments = _load_json_segments(voice_timeline_json)
        voice_ok = [item for item in voice_segments if _segment_status(item) == "ok"]
        subtitle_events = load_subtitle_events(subtitle_srt or subtitle_ass)
        text_regions = load_text_regions(text_region_timeline_json)

        transcript_by_id = _by_id(transcript_segments)
        voice_by_id = _by_id(voice_ok)
        report.counts = {
            "original_segment_count": len(transcript_segments),
            "translated_segment_count": len(translated_segments),
            "translated_ok_count": len(translated_ok),
            "voice_segment_count": len(voice_ok),
            "subtitle_segment_count": len(subtitle_events),
            "text_region_count": len(text_regions),
        }

        self._check_paths(report, opts)
        self._check_segment_counts(report, transcript_segments, translated_segments, translated_ok)
        self._check_voice(report, translated_ok, voice_by_id, transcript_by_id, opts, bool(voice_timeline_json))
        self._check_subtitles(report, translated_ok, subtitle_events, opts, bool(subtitle_ass or subtitle_srt))
        self._check_semantic_qa(report, translated_ok, transcript_by_id)
        self._check_text_removal(
            report,
            text_regions,
            source_video=source_video,
            processed_video=processed_video,
            text_removal_report_json=text_removal_report_json,
            text_removal_configured=text_removal_configured,
            options=opts,
        )

        report.can_render = report.critical_error_count == 0
        self.write_report(report, output_dir)
        self._log_report_summary(report, on_log)
        return report

    def render_final(
        self,
        *,
        source_video: str,
        processed_video: str,
        final_audio: str,
        subtitle_ass: str,
        output_video: str,
        subtitle_srt: str = "",
        transcript_segments_json: str = "",
        translated_segments_json: str = "",
        voice_timeline_json: str = "",
        text_region_timeline_json: str = "",
        text_removal_report_json: str = "",
        text_removal_configured: bool = False,
        report_dir: str | Path | None = None,
        check_options: FinalSyncCheckOptions | None = None,
        render_options: FinalRenderOptions | None = None,
        cancel_event: Event | None = None,
        on_log: LogCallback | None = None,
    ) -> FinalRenderResult:
        render_opts = (render_options or FinalRenderOptions()).normalized()
        output = Path(output_video)
        output.parent.mkdir(parents=True, exist_ok=True)
        report_output_dir = Path(report_dir) if report_dir else output.parent
        check_opts = (check_options or FinalSyncCheckOptions()).normalized()
        check_opts.require_final_audio = True
        report = self.check_before_render(
            source_video=source_video,
            processed_video=processed_video,
            final_audio=final_audio,
            subtitle_ass=subtitle_ass,
            subtitle_srt=subtitle_srt,
            transcript_segments_json=transcript_segments_json,
            translated_segments_json=translated_segments_json,
            voice_timeline_json=voice_timeline_json,
            text_region_timeline_json=text_region_timeline_json,
            text_removal_report_json=text_removal_report_json,
            text_removal_configured=text_removal_configured,
            output_dir=report_output_dir,
            options=check_opts,
            on_log=on_log,
        )
        report.render_preset = normalize_final_preset(render_opts.preset)
        if report.critical_error_count:
            message = (
                f"Kiểm tra đồng bộ phát hiện {report.critical_error_count} lỗi nghiêm trọng trước render. "
                f"Xem report: {report.report_txt_path}"
            )
            _log(on_log, f"[final-render] warning={message}")
            if render_opts.stop_on_critical:
                self.write_report(report, report_output_dir)
                raise ValidationError(message)

        source_duration = self.ffmpeg.probe_duration(source_video) or self.ffmpeg.probe_duration(processed_video)
        command = self.build_render_command(
            processed_video=processed_video,
            final_audio=final_audio,
            subtitle_ass=subtitle_ass,
            output_video=str(output),
            source_duration=source_duration,
            options=render_opts,
        )
        report.command = list(command)
        self.write_report(report, report_output_dir)
        _log(on_log, f"[final-render] command={format_command(command)}")
        exit_code = self.ffmpeg.run_command(
            command,
            on_stderr=lambda line: _log(on_log, f"FFmpeg: {line}"),
            cancel_event=cancel_event,
        )
        duration_match = self.update_after_render(
            report,
            output_video=str(output),
            source_video=source_video,
            output_dir=report_output_dir,
            duration_tolerance=render_opts.duration_tolerance,
            on_log=on_log,
        )
        return FinalRenderResult(
            output_path=str(output),
            command=command,
            exit_code=exit_code,
            report_json_path=report.report_json_path,
            report_txt_path=report.report_txt_path,
            duration_match=duration_match,
            report=report,
        )

    def build_render_command(
        self,
        *,
        processed_video: str,
        final_audio: str,
        subtitle_ass: str,
        output_video: str,
        source_duration: float | None = None,
        options: FinalRenderOptions | None = None,
    ) -> list[str]:
        opts = (options or FinalRenderOptions()).normalized()
        ffmpeg_path = str(getattr(self.ffmpeg, "ffmpeg_path", "ffmpeg") or "ffmpeg")
        command = [
            ffmpeg_path,
            "-y",
            "-hide_banner",
            "-i",
            processed_video,
            "-i",
            final_audio,
        ]
        if subtitle_ass and Path(subtitle_ass).exists():
            command.extend(["-vf", f"subtitles='{escape_filter_path(str(subtitle_ass))}'"])
        command.extend(["-map", "0:v:0", "-map", "1:a:0"])
        if source_duration and source_duration > 0:
            command.extend(["-t", f"{float(source_duration):.3f}"])
        command.extend(
            [
                "-c:v",
                opts.encoder,
                *video_encoder_quality_args(opts.encoder, opts.crf, opts.ffmpeg_preset),
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                opts.audio_bitrate,
                "-map_metadata",
                "0",
                "-movflags",
                "+faststart",
                output_video,
            ]
        )
        return command

    def update_after_render(
        self,
        report: FinalSyncReport,
        *,
        output_video: str,
        source_video: str,
        output_dir: str | Path,
        duration_tolerance: float = 0.3,
        on_log: LogCallback | None = None,
    ) -> bool | None:
        source_duration = self.ffmpeg.probe_duration(source_video)
        output_duration = self.ffmpeg.probe_duration(output_video)
        duration_match: bool | None = None
        if source_duration is not None and output_duration is not None:
            duration_match = abs(float(source_duration) - float(output_duration)) <= max(
                0.05, float(duration_tolerance or 0.3)
            )
            if not duration_match:
                report.issues.append(
                    FinalSyncIssue(
                        severity="error",
                        code="final_duration_mismatch",
                        message=(
                            f"Duration video cuối lệch nguồn: output={output_duration:.3f}s, "
                            f"source={source_duration:.3f}s."
                        ),
                    )
                )
        report.post_render = {
            "output_video": str(output_video),
            "source_duration": source_duration,
            "output_duration": output_duration,
            "duration_tolerance": max(0.05, float(duration_tolerance or 0.3)),
            "duration_match": duration_match,
        }
        report.can_render = report.critical_error_count == 0
        self.write_report(report, output_dir)
        if duration_match is True:
            _log(on_log, f"[final-render] complete output={output_video} duration_match=true")
        elif duration_match is False:
            _log(on_log, f"[final-render] complete output={output_video} duration_match=false")
        else:
            _log(on_log, f"[final-render] complete output={output_video} duration_match=unknown")
        return duration_match

    def write_report(self, report: FinalSyncReport, output_dir: str | Path) -> tuple[str, str]:
        root = Path(output_dir)
        root.mkdir(parents=True, exist_ok=True)
        json_path = root / "final_sync_report.json"
        txt_path = root / "final_sync_report.txt"
        report.report_json_path = str(json_path)
        report.report_txt_path = str(txt_path)
        json_path.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        txt_path.write_text(format_report_text(report), encoding="utf-8")
        return str(json_path), str(txt_path)

    def _check_paths(self, report: FinalSyncReport, options: FinalSyncCheckOptions) -> None:
        if not _path_exists(report.source_video):
            report.issues.append(
                FinalSyncIssue("error", "missing_source_video", f"Không tìm thấy video nguồn: {report.source_video}")
            )
        if not _path_exists(report.processed_video):
            report.issues.append(
                FinalSyncIssue(
                    "error",
                    "missing_processed_video",
                    f"Không tìm thấy video đã xử lý chữ gốc: {report.processed_video}",
                )
            )
        if options.require_final_audio and not _path_exists(report.final_audio):
            report.issues.append(
                FinalSyncIssue("error", "missing_final_audio", f"Không tìm thấy final_audio: {report.final_audio}")
            )
        elif report.final_audio and not _path_exists(report.final_audio):
            report.issues.append(
                FinalSyncIssue("warning", "missing_final_audio", f"Không tìm thấy final_audio: {report.final_audio}")
            )
        if options.require_subtitle_segments and not (
            _path_exists(report.subtitle_ass) or _path_exists(report.subtitle_srt)
        ):
            report.issues.append(
                FinalSyncIssue(
                    "error", "missing_subtitle_file", "Không tìm thấy subtitle_target.ass hoặc subtitle_target.srt."
                )
            )

    def _check_segment_counts(
        self,
        report: FinalSyncReport,
        transcript_segments: list[dict[str, Any]],
        translated_segments: list[dict[str, Any]],
        translated_ok: list[dict[str, Any]],
    ) -> None:
        if not transcript_segments:
            report.issues.append(
                FinalSyncIssue(
                    "warning", "no_original_segments", "Không có transcript_segments.json hoặc không có segment gốc."
                )
            )
        if not translated_segments:
            report.issues.append(
                FinalSyncIssue(
                    "warning", "no_translated_segments", "Không có translated_segments.json hoặc không có segment dịch."
                )
            )
            return
        failed = [item for item in translated_segments if _segment_status(item) != "ok"]
        for item in failed:
            report.issues.append(
                FinalSyncIssue(
                    "error",
                    "translated_segment_failed",
                    str(item.get("error") or "Segment dịch đang ở trạng thái lỗi."),
                    segment_id=_segment_id(item),
                )
            )
        if transcript_segments and len(transcript_segments) != len(translated_segments):
            report.issues.append(
                FinalSyncIssue(
                    "warning",
                    "segment_count_mismatch",
                    f"Số segment gốc ({len(transcript_segments)}) khác số segment dịch ({len(translated_segments)}).",
                )
            )
        if translated_segments and not translated_ok:
            report.issues.append(
                FinalSyncIssue("error", "no_ok_translated_segments", "Không có segment dịch hợp lệ để render.")
            )

    def _check_voice(
        self,
        report: FinalSyncReport,
        translated_ok: list[dict[str, Any]],
        voice_by_id: dict[str, dict[str, Any]],
        transcript_by_id: dict[str, dict[str, Any]],
        options: FinalSyncCheckOptions,
        voice_timeline_was_requested: bool,
    ) -> None:
        if not voice_by_id:
            severity: IssueSeverity = "error" if options.require_voice_segments and translated_ok else "warning"
            if options.require_voice_segments or voice_timeline_was_requested:
                report.issues.append(
                    FinalSyncIssue(
                        severity,
                        "no_voice_segments",
                        "Không có voice_timeline.json hoặc không có voice segment hợp lệ.",
                    )
                )
            return
        for item in translated_ok:
            segment_id = _segment_id(item)
            voice = voice_by_id.get(segment_id)
            if not voice:
                report.missing_voice_segment_ids.append(segment_id)
                report.issues.append(
                    FinalSyncIssue(
                        "error", "missing_voice_segment", "Thiếu voice cho segment dịch.", segment_id=segment_id
                    )
                )
                continue
            original_duration = _duration_for_segment(item, fallback=transcript_by_id.get(segment_id))
            voice_duration = _safe_float(voice.get("final_duration"), 0.0)
            if voice_duration <= 0:
                voice_duration = _safe_float(voice.get("duration"), 0.0)
            if original_duration > 0 and voice_duration > original_duration + options.voice_duration_tolerance:
                report.voice_longer_segment_ids.append(segment_id)
                report.issues.append(
                    FinalSyncIssue(
                        "warning",
                        "voice_longer_than_segment",
                        f"Voice dài hơn thời lượng gốc: {voice_duration:.3f}s > {original_duration:.3f}s.",
                        segment_id=segment_id,
                    )
                )

    def _check_subtitles(
        self,
        report: FinalSyncReport,
        translated_ok: list[dict[str, Any]],
        subtitle_events: list[dict[str, Any]],
        options: FinalSyncCheckOptions,
        subtitle_was_requested: bool,
    ) -> None:
        if not subtitle_events:
            severity: IssueSeverity = "error" if options.require_subtitle_segments and translated_ok else "warning"
            if options.require_subtitle_segments or subtitle_was_requested:
                report.issues.append(
                    FinalSyncIssue(severity, "no_subtitle_segments", "Không có subtitle segment hợp lệ.")
                )
            return
        for item in translated_ok:
            segment_id = _segment_id(item)
            start = _safe_float(item.get("start_time"), 0.0)
            end = _safe_float(item.get("end_time"), start + _safe_float(item.get("duration"), 0.0))
            if end <= start:
                end = start + max(0.05, _safe_float(item.get("duration"), 0.0))
            if not _has_subtitle_overlap(start, end, subtitle_events, options.subtitle_min_overlap):
                report.missing_subtitle_segment_ids.append(segment_id)
                report.issues.append(
                    FinalSyncIssue(
                        "error",
                        "missing_subtitle_segment",
                        "Thiếu subtitle khớp timing cho segment.",
                        segment_id=segment_id,
                    )
                )

    def _check_semantic_qa(
        self,
        report: FinalSyncReport,
        translated_ok: list[dict[str, Any]],
        transcript_by_id: dict[str, dict[str, Any]],
    ) -> None:
        config = TranslationTimingConfig(target_language="vi").normalized()
        for item in translated_ok:
            segment_id = _segment_id(item)
            fallback = transcript_by_id.get(segment_id) or {}
            source_text = str(
                item.get("original_text") or fallback.get("original_text") or fallback.get("text") or ""
            ).strip()
            if not source_text:
                continue
            duration = _duration_for_segment(item, fallback=fallback)
            qa = _run_segment_semantic_qa(item, source_text=source_text, duration=duration, config=config)
            report.semantic_qa.append(qa)
            if qa["pass"]:
                continue
            spoken_codes = [issue["code"] for issue in qa["issues"] if issue.get("field") == "spoken_vi"]
            subtitle_codes = [issue["code"] for issue in qa["issues"] if issue.get("field") == "subtitle_vi"]
            if spoken_codes:
                report.issues.append(
                    FinalSyncIssue(
                        "error",
                        "semantic_spoken_invalid",
                        f"spoken_vi cut nghia ({', '.join(spoken_codes)}). Fix: {qa['fixed_spoken_vi'] or '(none)'}",
                        segment_id=segment_id,
                    )
                )
            if subtitle_codes:
                report.issues.append(
                    FinalSyncIssue(
                        "error",
                        "semantic_subtitle_invalid",
                        f"subtitle_vi cut nghia ({', '.join(subtitle_codes)}). Fix: {qa['fixed_subtitle_vi'] or '(none)'}",
                        segment_id=segment_id,
                    )
                )

    def _check_text_removal(
        self,
        report: FinalSyncReport,
        text_regions: list[dict[str, Any]],
        *,
        source_video: str,
        processed_video: str,
        text_removal_report_json: str,
        text_removal_configured: bool,
        options: FinalSyncCheckOptions,
    ) -> None:
        if not text_regions:
            return
        removal_done = _processed_video_is_distinct(source_video, processed_video) or _text_removal_report_passed(
            text_removal_report_json
        )
        if removal_done:
            return
        report.unremoved_text_region_count = len(text_regions)
        if text_removal_configured:
            report.issues.append(
                FinalSyncIssue(
                    "warning",
                    "text_removal_configured_but_not_materialized",
                    f"Có {len(text_regions)} vùng chữ gốc; bước che đang cấu hình trong render cuối, chưa có video trung gian riêng.",
                )
            )
            return
        severity: IssueSeverity = "error" if options.require_text_removed else "warning"
        report.issues.append(
            FinalSyncIssue(
                severity,
                "text_regions_not_removed",
                f"Còn {len(text_regions)} vùng chữ gốc chưa có bằng chứng đã blur/xóa.",
            )
        )

    def _log_report_summary(self, report: FinalSyncReport, on_log: LogCallback | None) -> None:
        _log(
            on_log,
            "[final-sync] "
            f"original={report.counts.get('original_segment_count', 0)} "
            f"translated={report.counts.get('translated_segment_count', 0)} "
            f"voice={report.counts.get('voice_segment_count', 0)} "
            f"subtitle={report.counts.get('subtitle_segment_count', 0)} "
            f"errors={report.critical_error_count} warnings={report.warning_count} "
            f"report={report.report_json_path}",
        )
        for issue in report.issues:
            _log(on_log, f"[final-sync] {issue.severity} {issue.code} {issue.segment_id} {issue.message}".strip())


def normalize_final_preset(value: str | None) -> FinalRenderPreset:
    key = _normalize_key(value or "balanced")
    mapping: dict[str, FinalRenderPreset] = {
        "fast": "fast",
        "nhanh": "fast",
        "balanced": "balanced",
        "balance": "balanced",
        "canbang": "balanced",
        "can_bang": "balanced",
        "cân_bằng": "balanced",
        "cânbằng": "balanced",
        "quality": "quality",
        "highquality": "quality",
        "chatluongcao": "quality",
        "chat_luong_cao": "quality",
        "chất_lượng_cao": "quality",
        "chấtlượngcao": "quality",
    }
    return mapping.get(key, "balanced")


def load_subtitle_events(path: str | Path | None) -> list[dict[str, Any]]:
    if not path:
        return []
    source = Path(path)
    if not source.exists():
        return []
    suffix = source.suffix.lower()
    text = source.read_text(encoding="utf-8-sig", errors="replace")
    if suffix == ".ass":
        return _parse_ass_events(text)
    return _parse_srt_events(text)


def load_text_regions(path: str | Path | None) -> list[dict[str, Any]]:
    if not path:
        return []
    source = Path(path)
    if not source.exists():
        return []
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if isinstance(data, dict):
        entries = data.get("timeline") or data.get("regions") or data.get("segments") or []
    else:
        entries = data
    if not isinstance(entries, list):
        return []
    regions: list[dict[str, Any]] = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        bbox = item.get("bbox") or item.get("bbox_union") or {}
        if not isinstance(bbox, dict):
            continue
        width = int(_safe_float(bbox.get("w", bbox.get("width")), 0))
        height = int(_safe_float(bbox.get("h", bbox.get("height")), 0))
        if width <= 0 or height <= 0:
            continue
        regions.append(
            {
                "id": str(item.get("id") or ""),
                "start_time": _safe_float(item.get("start_time"), _safe_float(item.get("timestamp"), 0.0)),
                "end_time": _safe_float(item.get("end_time"), _safe_float(item.get("timestamp"), 0.0)),
                "bbox": {
                    "x": int(_safe_float(bbox.get("x"), 0)),
                    "y": int(_safe_float(bbox.get("y"), 0)),
                    "w": width,
                    "h": height,
                },
            }
        )
    return regions


def format_report_text(report: FinalSyncReport) -> str:
    counts = report.counts
    lines = [
        "KIEM TRA DONG BO & RENDER CUOI",
        f"Thoi gian: {report.generated_at}",
        f"Video nguon: {report.source_video}",
        f"Video da xu ly chu goc: {report.processed_video}",
        f"Final audio: {report.final_audio or '(chua co)'}",
        f"Subtitle ASS: {report.subtitle_ass or '(chua co)'}",
        "",
        "Tong hop:",
        f"- Segment goc: {counts.get('original_segment_count', 0)}",
        f"- Segment dich: {counts.get('translated_segment_count', 0)}",
        f"- Voice segment: {counts.get('voice_segment_count', 0)}",
        f"- Subtitle segment: {counts.get('subtitle_segment_count', 0)}",
        f"- Vung chu goc OCR: {counts.get('text_region_count', 0)}",
        f"- Thieu voice: {len(report.missing_voice_segment_ids)}",
        f"- Thieu subtitle: {len(report.missing_subtitle_segment_ids)}",
        f"- Voice dai hon segment goc: {len(report.voice_longer_segment_ids)}",
        f"- Vung chu goc chua xu ly: {report.unremoved_text_region_count}",
        f"- Loi nghiem trong: {report.critical_error_count}",
        f"- Canh bao: {report.warning_count}",
        f"- Co the render: {'co' if report.can_render else 'khong'}",
    ]
    if report.missing_voice_segment_ids:
        lines.extend(["", "Segment thieu voice:", ", ".join(report.missing_voice_segment_ids)])
    if report.missing_subtitle_segment_ids:
        lines.extend(["", "Segment thieu subtitle:", ", ".join(report.missing_subtitle_segment_ids)])
    if report.voice_longer_segment_ids:
        lines.extend(["", "Segment voice dai hon khung goc:", ", ".join(report.voice_longer_segment_ids)])
    if report.issues:
        lines.append("")
        lines.append("Chi tiet van de:")
        for issue in report.issues:
            segment = f" [{issue.segment_id}]" if issue.segment_id else ""
            lines.append(f"- {issue.severity.upper()} {issue.code}{segment}: {issue.message}")
    if report.command:
        lines.extend(["", "Lenh FFmpeg:", format_command(report.command)])
    if report.post_render:
        lines.extend(
            [
                "",
                "Kiem tra sau render:",
                f"- Output: {report.post_render.get('output_video')}",
                f"- Duration nguon: {report.post_render.get('source_duration')}",
                f"- Duration output: {report.post_render.get('output_duration')}",
                f"- Duration khop: {report.post_render.get('duration_match')}",
            ]
        )
    return "\n".join(lines) + "\n"


def _load_json_segments(path: str | Path | None) -> list[dict[str, Any]]:
    if not path:
        return []
    source = Path(path)
    if not source.exists():
        return []
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    entries = (data.get("segments") or []) if isinstance(data, dict) else data
    if not isinstance(entries, list):
        return []
    return [item for item in entries if isinstance(item, dict)]


def _run_segment_semantic_qa(
    item: dict[str, Any],
    *,
    source_text: str,
    duration: float,
    config: TranslationTimingConfig,
) -> dict[str, Any]:
    full_vi = _clean_translation_text(item.get("full_vi") or item.get("translated_text") or "")
    spoken_vi = _clean_translation_text(item.get("spoken_vi") or item.get("translated_text") or full_vi)
    subtitle_vi = _clean_translation_text(item.get("subtitle_vi") or item.get("translated_text") or spoken_vi)

    issues: list[dict[str, str]] = []
    spoken_codes = _semantic_candidate_issue_codes(source_text, full_vi, spoken_vi)
    subtitle_codes = _semantic_candidate_issue_codes(source_text, full_vi, subtitle_vi)
    issues.extend({"field": "spoken_vi", "code": code} for code in spoken_codes)
    issues.extend({"field": "subtitle_vi", "code": code} for code in subtitle_codes)

    return {
        "id": _segment_id(item),
        "pass": not issues,
        "severity": "error" if issues else "warning",
        "issues": issues,
        "fixed_spoken_vi": _semantic_candidate_fix(source_text, spoken_vi, duration=duration, config=config),
        "fixed_subtitle_vi": _semantic_candidate_fix(source_text, subtitle_vi, duration=duration, config=config),
        "full_vi": full_vi,
        "spoken_vi": spoken_vi,
        "subtitle_vi": subtitle_vi,
    }


def _semantic_candidate_issue_codes(source_text: str, full_vi: str, candidate: str) -> list[str]:
    cleaned_candidate = _clean_translation_text(candidate)
    if not cleaned_candidate:
        return ["empty_text"]
    codes: list[str] = []
    gate_issue = _semantic_gate_issue(cleaned_candidate, source_text)
    if gate_issue:
        codes.append(gate_issue)
    full_numbers = re.findall(r"\d+(?::\d+)?", _clean_translation_text(full_vi))
    if full_numbers and any(number not in cleaned_candidate for number in full_numbers):
        codes.append("missing_time_or_number")
    if _loses_named_anchor(source_text, full_vi, cleaned_candidate):
        codes.append("missing_named_anchor")
    return list(dict.fromkeys(codes))


def _semantic_candidate_fix(
    source_text: str,
    candidate: str,
    *,
    duration: float,
    config: TranslationTimingConfig,
) -> str:
    cleaned_candidate = _clean_translation_text(candidate)
    if cleaned_candidate and not _semantic_gate_issue(cleaned_candidate, source_text):
        return cleaned_candidate
    repaired = _repair_semantic_translation(source_text, duration=max(0.1, duration), config=config)
    return _clean_translation_text(repaired or cleaned_candidate)


def _loses_named_anchor(source_text: str, full_vi: str, candidate: str) -> bool:
    names = _extract_candidate_names(source_text) | _extract_candidate_names(full_vi)
    if not names:
        return False
    reference = f"{source_text} {full_vi}"
    reference_folded = _ascii_fold(reference)
    candidate_folded = _ascii_fold(candidate)
    required = {name for name in names if name in reference_folded}
    return bool(required) and not any(name in candidate_folded for name in required)


def _extract_candidate_names(text: str) -> set[str]:
    ignored = {"i", "a", "an", "and", "but", "on", "oh", "uh", "yo"}
    names: set[str] = set()
    for match in re.finditer(r"\b[A-Z][A-Za-z']+\b", str(text or "")):
        folded = _ascii_fold(match.group(0))
        if folded not in ignored:
            names.add(folded)
    return names


def _by_id(segments: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {_segment_id(item): item for item in segments if _segment_id(item)}


def _segment_id(item: dict[str, Any]) -> str:
    return str(item.get("id") or item.get("segment_id") or "").strip()


def _segment_status(item: dict[str, Any]) -> str:
    return str(item.get("status") or "ok").strip().lower() or "ok"


def _duration_for_segment(item: dict[str, Any], *, fallback: dict[str, Any] | None = None) -> float:
    duration = _safe_float(item.get("duration"), 0.0)
    if duration > 0:
        return duration
    start = _safe_float(item.get("start_time"), 0.0)
    end = _safe_float(item.get("end_time"), start)
    if end > start:
        return end - start
    if fallback:
        return _duration_for_segment(fallback)
    return 0.0


def _parse_srt_events(text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    pattern = re.compile(
        r"(?P<start>\d{2}:\d{2}:\d{2},\d{3})\s*-->\s*(?P<end>\d{2}:\d{2}:\d{2},\d{3})(?P<body>.*?)(?:\n\s*\n|\Z)",
        re.S,
    )
    for match in pattern.finditer(text.replace("\r\n", "\n")):
        events.append(
            {
                "start_time": _parse_srt_time(match.group("start")),
                "end_time": _parse_srt_time(match.group("end")),
                "text": _clean_subtitle_text(match.group("body")),
            }
        )
    return [item for item in events if item["end_time"] > item["start_time"]]


def _parse_ass_events(text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip("\ufeff")
        if not line.startswith("Dialogue:"):
            continue
        payload = line.split(":", 1)[1].lstrip()
        parts = payload.split(",", 9)
        if len(parts) < 10:
            continue
        start = _parse_ass_time(parts[1])
        end = _parse_ass_time(parts[2])
        if end <= start:
            continue
        events.append({"start_time": start, "end_time": end, "text": _clean_subtitle_text(parts[9])})
    return events


def _parse_srt_time(value: str) -> float:
    hours, minutes, rest = value.split(":", 2)
    seconds, millis = rest.split(",", 1)
    return int(hours) * 3600 + int(minutes) * 60 + int(seconds) + int(millis) / 1000.0


def _parse_ass_time(value: str) -> float:
    hours, minutes, rest = value.strip().split(":", 2)
    seconds = float(rest)
    return int(hours) * 3600 + int(minutes) * 60 + seconds


def _clean_subtitle_text(text: str) -> str:
    value = re.sub(r"\{[^}]*\}", " ", text or "")
    value = value.replace("\\N", " ").replace("\n", " ")
    return re.sub(r"\s+", " ", value).strip()


def _has_subtitle_overlap(start: float, end: float, events: list[dict[str, Any]], min_overlap: float) -> bool:
    for event in events:
        overlap = min(end, float(event["end_time"])) - max(start, float(event["start_time"]))
        if overlap >= min_overlap:
            return True
    return False


def _path_exists(path: str | Path | None) -> bool:
    return bool(path) and Path(path).exists()


def _processed_video_is_distinct(source_video: str, processed_video: str) -> bool:
    if not processed_video or not _path_exists(processed_video):
        return False
    if not source_video:
        return True
    try:
        return Path(processed_video).resolve() != Path(source_video).resolve()
    except OSError:
        return str(processed_video) != str(source_video)


def _text_removal_report_passed(path: str | Path | None) -> bool:
    if not path or not Path(path).exists():
        return False
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(data, dict):
        return False
    if data.get("skipped") is True:
        return False
    return int(data.get("region_count") or 0) > 0 and bool(data.get("output_video"))


def _safe_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _normalize_key(value: str) -> str:
    return re.sub(r"[\s\-.]+", "_", str(value or "").strip().lower()).strip("_")


def _log(on_log: LogCallback | None, message: str) -> None:
    if on_log:
        on_log(message)
