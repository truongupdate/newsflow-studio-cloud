from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.core.models.subtitle import SubtitleSegment, SubtitleTrack
from app.core.old_subtitle_cleaner import SubtitleCleanOptions
from app.core.render.ffmpeg_builder import FfmpegCommandBuilder
from app.core.services.ffmpeg_service import FfmpegService
from app.core.services.tts_service import EdgeTtsService
from app.core.subtitle_overlay import SubtitleOverlayOptions, SubtitleOverlayRenderer
from tools.evaluate_video_output import evaluate_video


SOURCE_DEFAULT = r"C:\Users\truon\Downloads\video reup souece\douyin\làm quen\SnapVideoTools-1777871761501.mp4"
VOICE_DEFAULT = "vi-VN-NamMinhNeural"


@dataclass(slots=True)
class QaRenderSettings:
    blur_strength: int = 24
    title_blur_strength: int = 30
    bottom_box_opacity: int = 42
    title_box_opacity: int = 34
    bottom_padding: int = 0
    subtitle_font_size: int = 40
    subtitle_margin_v: int = 38
    original_audio_volume: float = 0.18
    voice_volume: float = 1.85
    crf: int = 20
    max_tts_speed: float = 1.32


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    source = Path(args.source)
    if not source.exists():
        raise FileNotFoundError(f"Khong tim thay video goc: {source}")
    output_root = Path(args.output_root)
    output_root.mkdir(parents=True, exist_ok=True)
    qa_root = output_root / "qa_runs"
    qa_root.mkdir(parents=True, exist_ok=True)
    cache_root = output_root / "qa_cache"
    cache_root.mkdir(parents=True, exist_ok=True)

    settings = QaRenderSettings()
    history: list[dict[str, Any]] = _load_score_history(qa_root / "score_history.json")
    best: tuple[float, Path, dict[str, Any], Path] | None = None
    start_index = _next_run_index(qa_root)

    for offset in range(max(1, int(args.max_rounds))):
        run_index = start_index + offset
        run_dir = qa_root / f"run_{run_index:03d}"
        run_dir.mkdir(parents=True, exist_ok=True)
        print(f"[AutoQA] run {run_index:03d}: render settings={asdict(settings)}", flush=True)

        segments = _translated_segments()
        translated_json = run_dir / "translated_segments.json"
        translated_json.write_text(json.dumps({"segments": segments}, ensure_ascii=False, indent=2), encoding="utf-8")
        ass_path = run_dir / "render.ass"
        _write_ass(ass_path, segments, settings)
        voice_timeline = _generate_voice_track(
            segments,
            run_dir=run_dir,
            cache_root=cache_root,
            settings=settings,
            ffmpeg_path=args.ffmpeg,
            ffprobe_path=args.ffprobe,
        )
        candidate = run_dir / "video_result.mp4"
        _render_candidate(
            source,
            candidate,
            ass_path=ass_path,
            voice_path=Path(voice_timeline["full_voice_track"]),
            settings=settings,
            ffmpeg_path=args.ffmpeg,
        )
        report = evaluate_video(
            source,
            candidate,
            report_json=run_dir / "eval_report.json",
            report_md=run_dir / "eval_report.md",
            evidence_dir=run_dir,
            subtitle_ass=ass_path,
            voice_timeline=run_dir / "voice_timeline.json",
            ffmpeg_path=args.ffmpeg,
            ffprobe_path=args.ffprobe,
        )
        score = float(report["total_score"])
        history_entry = {
            "run": run_index,
            "score": score,
            "blocking_errors": report.get("blocking_errors") or [],
            "settings": asdict(settings),
            "video": str(candidate),
        }
        history.append(history_entry)
        print(
            f"[AutoQA] run {run_index:03d}: score={score:.2f}, blocking={len(history_entry['blocking_errors'])}",
            flush=True,
        )
        if best is None or score > best[0]:
            best = (score, candidate, report, run_dir)
        if _passed(report, args.pass_score):
            break
        settings = _improve_settings(settings, report)

    if best is None:
        raise RuntimeError("AutoQA khong tao duoc video nao.")
    _, best_video, best_report, best_run_dir = best
    final_video = output_root / "final.mp4"
    final_json = output_root / "eval_report.json"
    final_md = output_root / "eval_report.md"
    shutil.copy2(best_video, final_video)
    for artifact_name in ("render.ass", "voice_timeline.json", "translated_segments.json"):
        artifact_path = best_run_dir / artifact_name
        if artifact_path.exists():
            shutil.copy2(artifact_path, output_root / artifact_name)
    shutil.copy2(best_run_dir / "eval_report.json", final_json)
    shutil.copy2(best_run_dir / "eval_report.md", final_md)
    (qa_root / "score_history.json").write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "final_video": str(final_video),
                "eval_report_json": str(final_json),
                "eval_report_md": str(final_md),
                "best_score": best_report["total_score"],
                "blocking_errors": best_report.get("blocking_errors") or [],
                "history": history,
            },
            ensure_ascii=False,
            indent=2,
        ),
        flush=True,
    )
    return 0


def _generate_voice_track(
    segments: list[dict[str, Any]],
    *,
    run_dir: Path,
    cache_root: Path,
    settings: QaRenderSettings,
    ffmpeg_path: str,
    ffprobe_path: str,
) -> dict[str, Any]:
    raw_dir = cache_root / "edge_raw_namminh"
    processed_dir = run_dir / "voice_segments"
    processed_dir.mkdir(parents=True, exist_ok=True)
    full_track = run_dir / "voice_timed.wav"
    timeline_json = run_dir / "voice_timeline.json"

    track = SubtitleTrack(
        language="vi",
        name="AutoQA Vietnamese voice",
        segments=[
            SubtitleSegment(
                start_ms=int(round(float(item["start_time"]) * 1000)),
                end_ms=int(round(float(item["end_time"]) * 1000)),
                text=str(item["translated_text"]),
            )
            for item in segments
        ],
    )
    tts = EdgeTtsService()
    started = time.monotonic()
    raw_paths = tts.synthesize_track(
        track,
        str(raw_dir),
        voice=VOICE_DEFAULT,
        rate="+12%",
        pitch="+4Hz",
        use_translation=False,
        parallelism=8,
        reuse_cache=True,
        on_progress=lambda done, total, elapsed: print(
            f"[AutoQA] TTS {done}/{total} elapsed={elapsed:.1f}s", flush=True
        )
        if done == total or done % 10 == 0
        else None,
    )
    ffmpeg = FfmpegService(ffmpeg_path, ffprobe_path)
    entries: list[dict[str, Any]] = []
    processed_paths: list[str] = []
    start_times_ms: list[int] = []
    for index, (item, raw_path) in enumerate(zip(segments, raw_paths, strict=True), start=1):
        target_duration = max(0.45, float(item["end_time"]) - float(item["start_time"]))
        final_path = processed_dir / f"voice_{index:04d}.wav"
        raw_duration = ffmpeg.probe_duration(raw_path) or target_duration
        speed_factor = _speed_for_duration(raw_duration, target_duration, settings.max_tts_speed)
        command = _build_process_voice_command(
            ffmpeg_path,
            raw_path,
            str(final_path),
            target_duration=target_duration,
            speed_factor=speed_factor,
        )
        _run(command)
        final_duration = ffmpeg.probe_duration(str(final_path)) or target_duration
        processed_paths.append(str(final_path))
        start_times_ms.append(int(round(float(item["start_time"]) * 1000)))
        entries.append(
            {
                "id": item["id"],
                "start_time": round(float(item["start_time"]), 3),
                "end_time": round(float(item["end_time"]), 3),
                "duration": round(target_duration, 3),
                "text": item["translated_text"],
                "status": "ok",
                "raw_audio_path": raw_path,
                "audio_path": str(final_path),
                "raw_duration": round(float(raw_duration), 3),
                "final_duration": round(float(final_duration), 3),
                "speed_factor": round(float(speed_factor), 4),
            }
        )
    _merge_segments(ffmpeg_path, processed_paths, start_times_ms, full_track, run_dir / "voice_mix_chunks")
    result = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "full_voice_track": str(full_track),
        "voice_segments_dir": str(processed_dir),
        "voice_timeline_json": str(timeline_json),
        "options": {
            "voice": VOICE_DEFAULT,
            "rate": "+12%",
            "pitch": "+4Hz",
            "max_speed": settings.max_tts_speed,
        },
        "summary": {
            "segment_count": len(segments),
            "success_count": len(entries),
            "failed_count": 0,
            "runtime_seconds": round(time.monotonic() - started, 3),
        },
        "segments": entries,
    }
    timeline_json.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def _render_candidate(
    source: Path,
    output_path: Path,
    *,
    ass_path: Path,
    voice_path: Path,
    settings: QaRenderSettings,
    ffmpeg_path: str,
) -> None:
    renderer = SubtitleOverlayRenderer(ffmpeg_path)
    clean_regions = _clean_regions(settings)
    options = SubtitleOverlayOptions(
        burn_subtitle=True,
        cover_old_subtitle=True,
        original_audio_volume=settings.original_audio_volume,
        voice_volume=settings.voice_volume,
        crf=settings.crf,
        encoder="libx264",
        render_speed="fast",
        target_width=1280,
        target_height=720,
        extra_clean_regions=clean_regions,
    )
    renderer.render(
        str(source),
        str(output_path),
        subtitle_path=str(ass_path),
        voice_path=str(voice_path),
        options=options,
        on_log=lambda line: print(f"[AutoQA] FFmpeg: {line}", flush=True),
    )


def _clean_regions(settings: QaRenderSettings) -> list[SubtitleCleanOptions]:
    pad = max(0, int(settings.bottom_padding))
    return [
        SubtitleCleanOptions(
            x=260,
            y=135,
            width=720,
            height=360,
            blur_enabled=True,
            blur_strength=settings.title_blur_strength,
            box_enabled=True,
            box_opacity=settings.title_box_opacity,
            start_time=0.0,
            end_time=3.25,
        ),
        SubtitleCleanOptions(
            x=455,
            y=452,
            width=370,
            height=125,
            blur_enabled=True,
            blur_strength=settings.title_blur_strength,
            box_enabled=True,
            box_opacity=settings.title_box_opacity,
            start_time=0.0,
            end_time=3.25,
        ),
        SubtitleCleanOptions(
            x=1015,
            y=15,
            width=140,
            height=330,
            blur_enabled=True,
            blur_strength=22,
            box_enabled=True,
            box_opacity=24,
            start_time=0.0,
            end_time=18.0,
        ),
        SubtitleCleanOptions(
            x=max(0, 250 - pad),
            y=max(0, 580 - pad // 2),
            width=780 + pad * 2,
            height=86 + pad,
            blur_enabled=True,
            blur_strength=settings.blur_strength,
            box_enabled=True,
            box_opacity=settings.bottom_box_opacity,
            start_time=3.0,
            end_time=54.5,
        ),
        SubtitleCleanOptions(
            x=250,
            y=300,
            width=790,
            height=260,
            blur_enabled=True,
            blur_strength=settings.title_blur_strength,
            box_enabled=True,
            box_opacity=26,
            start_time=56.0,
            end_time=61.4,
        ),
        SubtitleCleanOptions(
            x=max(0, 250 - pad),
            y=max(0, 592 - pad // 2),
            width=780 + pad * 2,
            height=84 + pad,
            blur_enabled=True,
            blur_strength=settings.blur_strength,
            box_enabled=True,
            box_opacity=settings.bottom_box_opacity,
            start_time=61.0,
            end_time=128.4,
        ),
        SubtitleCleanOptions(
            x=165,
            y=318,
            width=950,
            height=355,
            blur_enabled=True,
            blur_strength=settings.title_blur_strength,
            box_enabled=True,
            box_opacity=settings.title_box_opacity,
            start_time=127.8,
            end_time=135.3,
        ),
    ]


def _translated_segments() -> list[dict[str, Any]]:
    raw = [
        (3.00, 4.97, "Cậu định đi ăn không?"),
        (5.01, 8.27, "Tôi hai ngày rồi chưa ăn."),
        (8.29, 10.88, "Cậu đãi tôi một bữa được không?"),
        (10.92, 13.26, "Cậu muốn ăn gì?"),
        (13.28, 15.25, "Cậu ăn gì thì tôi ăn nấy."),
        (15.28, 16.24, "Quay gì vậy?"),
        (16.28, 17.22, "Quay cuộc sống thôi."),
        (17.28, 19.35, "Vậy tôi uống cùng cậu một ly nhé."),
        (19.37, 21.22, "Tôi cũng giống cậu, vừa uống vừa ăn."),
        (21.28, 23.23, "Không sao, tôi đợi thì lấy thêm."),
        (23.28, 28.05, "Tôi chưa từng uống rượu trong căng tin, muốn thử thôi."),
        (28.09, 29.04, "Cậu thú vị đấy."),
        (29.09, 31.06, "Nếu cậu ngại gặp tôi, tôi đi trước."),
        (31.09, 34.06, "Nói thật, hôm nay nóng quá nên tôi mới muốn uống."),
        (34.09, 36.14, "Mình chia nhau một chút là được."),
        (36.16, 37.08, "Được rồi."),
        (38.09, 39.06, "Ăn ké thành công rồi."),
        (39.09, 41.05, "Được, cảm ơn cậu nhiều."),
        (41.09, 43.05, "Vậy tôi không làm phiền nữa."),
        (43.09, 46.20, "Vậy tôi thêm WeChat của cậu nhé."),
        (46.22, 49.17, "Lần sau nếu không có tiền ăn thì cứ tìm tôi."),
        (49.22, 51.19, "Tôi sẽ đãi cậu thêm một bữa."),
        (51.22, 53.28, "Tôi đi trước đây, tạm biệt."),
        (58.27, 60.31, "Hình như vẫn còn thiếu gì đó."),
        (61.23, 63.19, "Hai ngày nay tôi hơi kẹt."),
        (63.23, 65.18, "Chỉ đủ tiền mua đồ uống thôi."),
        (65.25, 66.70, "Cậu đãi tôi bữa cơm được không?"),
        (66.75, 67.50, "Cảm ơn cậu."),
        (67.49, 69.45, "Được rồi, mình tìm chỗ nhé."),
        (69.49, 71.45, "Bình thường cậu ngồi đâu ăn?"),
        (71.49, 73.45, "Hay ngồi bàn này đi."),
        (73.49, 75.57, "Tối ăn một trái bắp cũng no rồi."),
        (75.59, 77.45, "Buổi tối cậu có hay đói không?"),
        (77.49, 79.46, "Tôi thích ăn mấy món lặt vặt."),
        (79.49, 82.45, "Bát cháo đậu xanh này cũng là phần của tôi."),
        (82.49, 84.45, "Tôi thấy cậu gọi cháo cơ."),
        (84.49, 86.45, "Nhưng bắp lớn này cũng đủ no."),
        (86.49, 88.45, "Cảm ơn, cậu nếm thử bắp này đi."),
        (88.49, 89.46, "Ngon lắm."),
        (89.49, 90.45, "Ăn món này trước."),
        (90.49, 93.56, "Bắp hơi khô, đợi tôi một chút."),
        (93.62, 95.78, "Tôi đi lấy chai nước."),
        (95.82, 98.72, "Lấy hai chai để uống nhé."),
        (99.66, 100.62, "Hay uống loại này?"),
        (100.66, 101.98, "Tôi ít uống lắm."),
        (103.02, 104.16, "Muốn nếm thử không?"),
        (104.19, 106.15, "Không sao, đừng khách sáo."),
        (106.19, 107.14, "Tôi chưa uống."),
        (107.19, 108.13, "Lịch sự một chút."),
        (108.19, 109.13, "Cốc này rửa rồi."),
        (109.19, 110.14, "Cốc dùng một lần."),
        (110.19, 112.17, "Tôi cũng lâu rồi chưa uống."),
        (114.03, 115.99, "Nào, rót đầy cho cậu."),
        (116.03, 118.91, "Chúc cậu thi giữa kỳ thuận lợi."),
        (119.48, 121.44, "Thi một lần là qua nhé."),
        (121.48, 122.45, "Cảm ơn."),
        (122.48, 125.64, "Uống thêm một ngụm, lịch sự hơn rồi."),
        (125.90, 127.88, "Tạm biệt, tôi đi trước nhé."),
    ]
    return [
        {
            "id": f"line_{index:04d}",
            "start_time": start,
            "end_time": end,
            "duration": round(end - start, 3),
            "translated_text": text,
            "status": "ok",
        }
        for index, (start, end, text) in enumerate(raw, start=1)
    ]


def _write_ass(path: Path, segments: list[dict[str, Any]], settings: QaRenderSettings) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "PlayResX: 1280",
        "PlayResY: 720",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Default,Arial,{settings.subtitle_font_size},&H00FFFFFF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,3.8,0.9,2,80,80,{settings.subtitle_margin_v},1",
        "Style: Title,Arial,58,&H00FFFFFF,&H000000FF,&H00101010,&H00000000,-1,0,0,0,100,100,0,0,1,4.4,1.3,5,60,60,0,1",
        "Style: EndTitle,Arial,54,&H00FFFFFF,&H000000FF,&H00101010,&H00000000,-1,0,0,0,100,100,0,0,1,4.4,1.3,5,60,60,0,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        f"Dialogue: 0,{_ass_time(0.20)},{_ass_time(3.05)},Title,,0,0,0,,{_ass_text('ĂN KÉ CĂNG TIN')}\\N{_ass_text('Tập 1 - Đại học Nam Xương')}",
    ]
    for item in segments:
        lines.append(
            "Dialogue: 0,"
            f"{_ass_time(float(item['start_time']))},{_ass_time(float(item['end_time']))},"
            f"Default,,0,0,0,,{_ass_text(str(item['translated_text']))}"
        )
    lines.append(
        f"Dialogue: 0,{_ass_time(128.0)},{_ass_time(135.2)},EndTitle,,0,0,0,,"
        f"{_ass_text('Cảm ơn hai bạn sinh viên')}\\N{_ass_text('Hẹn gặp ở tập sau')}"
    )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _build_process_voice_command(
    ffmpeg_path: str,
    input_audio: str,
    output_audio: str,
    *,
    target_duration: float,
    speed_factor: float,
) -> list[str]:
    filters = [
        "[0:a]aresample=48000:async=1:first_pts=0",
        "aformat=sample_fmts=fltp:channel_layouts=stereo",
        "asetpts=PTS-STARTPTS",
        "silenceremove=start_periods=1:start_duration=0.05:start_threshold=-45dB:stop_periods=-1:stop_duration=0.18:stop_threshold=-45dB",
    ]
    if speed_factor > 1.0001:
        filters.append(_atempo_chain(speed_factor))
    filters.extend(
        [
            "loudnorm=I=-16:LRA=11:TP=-1.5",
            "alimiter=limit=0.95",
            f"apad=whole_dur={target_duration:.3f}",
            f"atrim=0:{target_duration:.3f}",
            "asetpts=PTS-STARTPTS[aout]",
        ]
    )
    return [
        ffmpeg_path,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        input_audio,
        "-filter_complex",
        ",".join(filters),
        "-map",
        "[aout]",
        "-c:a",
        "pcm_s16le",
        output_audio,
    ]


def _merge_segments(ffmpeg_path: str, paths: list[str], starts_ms: list[int], output: Path, chunk_dir: Path) -> None:
    if len(paths) <= 32:
        _run(FfmpegCommandBuilder(ffmpeg_path).build_merge_tts_segments(paths, starts_ms, str(output)))
        return
    chunk_dir.mkdir(parents=True, exist_ok=True)
    chunk_paths: list[str] = []
    chunk_starts: list[int] = []
    for index, offset in enumerate(range(0, len(paths), 32), start=1):
        chunk_paths_raw = paths[offset : offset + 32]
        chunk_starts_raw = starts_ms[offset : offset + 32]
        chunk_start = min(chunk_starts_raw)
        chunk_output = chunk_dir / f"voice_chunk_{index:03d}.wav"
        _run(
            FfmpegCommandBuilder(ffmpeg_path).build_merge_tts_segments(
                chunk_paths_raw,
                [value - chunk_start for value in chunk_starts_raw],
                str(chunk_output),
            )
        )
        chunk_paths.append(str(chunk_output))
        chunk_starts.append(chunk_start)
    _run(FfmpegCommandBuilder(ffmpeg_path).build_merge_tts_segments(chunk_paths, chunk_starts, str(output)))


def _speed_for_duration(raw_duration: float, target_duration: float, max_speed: float) -> float:
    if raw_duration <= target_duration + 0.08:
        return 1.0
    required = raw_duration / max(target_duration, 0.01)
    return round(max(1.0, min(float(max_speed), required)), 6)


def _atempo_chain(value: float) -> str:
    parts: list[float] = []
    factor = max(0.5, float(value))
    while factor > 2.0:
        parts.append(2.0)
        factor /= 2.0
    parts.append(factor)
    return ",".join(f"atempo={part:.6f}" for part in parts)


def _run(command: list[str]) -> None:
    completed = subprocess.run(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError((completed.stderr or completed.stdout or "Command failed").strip())


def _improve_settings(settings: QaRenderSettings, report: dict[str, Any]) -> QaRenderSettings:
    next_settings = QaRenderSettings(**asdict(settings))
    errors = " ".join(report.get("blocking_errors") or [])
    if "subtitle_original_removed_score" in errors:
        next_settings.bottom_padding = min(36, next_settings.bottom_padding + 10)
        next_settings.blur_strength = min(36, next_settings.blur_strength + 4)
        next_settings.title_blur_strength = min(38, next_settings.title_blur_strength + 3)
        next_settings.bottom_box_opacity = min(58, next_settings.bottom_box_opacity + 5)
        next_settings.title_box_opacity = min(48, next_settings.title_box_opacity + 4)
    if "target_subtitle_visible_score" in errors:
        next_settings.subtitle_font_size = min(44, next_settings.subtitle_font_size + 2)
        next_settings.subtitle_margin_v = max(28, next_settings.subtitle_margin_v - 2)
    if "audio_sync_score" in errors:
        next_settings.voice_volume = min(2.35, next_settings.voice_volume + 0.15)
        next_settings.original_audio_volume = max(0.12, next_settings.original_audio_volume - 0.02)
        next_settings.max_tts_speed = min(1.42, next_settings.max_tts_speed + 0.04)
    if "render_quality_score" in errors or "total_score" in errors:
        next_settings.crf = max(18, next_settings.crf - 1)
    return next_settings


def _passed(report: dict[str, Any], pass_score: float) -> bool:
    return float(report.get("total_score") or 0.0) >= pass_score and not (report.get("blocking_errors") or [])


def _next_run_index(qa_root: Path) -> int:
    indexes: list[int] = []
    for path in qa_root.glob("run_*"):
        if path.is_dir():
            try:
                indexes.append(int(path.name.split("_", 1)[1]))
            except (IndexError, ValueError):
                pass
    return (max(indexes) + 1) if indexes else 1


def _load_score_history(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]


def _ass_time(seconds: float) -> str:
    total_centiseconds = int(round(max(0.0, seconds) * 100))
    centiseconds = total_centiseconds % 100
    total_seconds = total_centiseconds // 100
    secs = total_seconds % 60
    minutes = (total_seconds // 60) % 60
    hours = total_seconds // 3600
    return f"{hours}:{minutes:02d}:{secs:02d}.{centiseconds:02d}"


def _ass_text(value: str) -> str:
    return value.replace("\\", "\\\\").replace("{", r"\{").replace("}", r"\}").replace("\n", r"\N")


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Render, evaluate, and self-improve the fixed review video output.")
    parser.add_argument("--source", default=SOURCE_DEFAULT)
    parser.add_argument("--output-root", default=str(Path("outputs") / "qa_self_improve"))
    parser.add_argument("--max-rounds", type=int, default=10)
    parser.add_argument("--pass-score", type=float, default=95.0)
    parser.add_argument("--ffmpeg", default=shutil.which("ffmpeg") or "ffmpeg")
    parser.add_argument("--ffprobe", default=shutil.which("ffprobe") or "ffprobe")
    return parser.parse_args(argv)


if __name__ == "__main__":
    raise SystemExit(main())
