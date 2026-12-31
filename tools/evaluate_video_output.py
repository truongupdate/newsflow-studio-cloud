from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

try:
    import cv2
    import numpy as np
except Exception:  # pragma: no cover - reported in blocking_errors at runtime
    cv2 = None
    np = None


DEFAULT_SAMPLE_COUNT = 15
CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


@dataclass(slots=True)
class VideoMeta:
    path: str
    duration: float
    width: int
    height: int
    fps: float
    bitrate: int
    has_audio: bool
    audio_bitrate: int


def evaluate_video(
    source: str | Path,
    output: str | Path,
    *,
    report_json: str | Path | None = None,
    report_md: str | Path | None = None,
    evidence_dir: str | Path | None = None,
    subtitle_ass: str | Path | None = None,
    voice_timeline: str | Path | None = None,
    text_region_timeline: str | Path | None = None,
    ffmpeg_path: str = "ffmpeg",
    ffprobe_path: str = "ffprobe",
) -> dict[str, Any]:
    source_path = Path(source)
    output_path = Path(output)
    if not source_path.exists():
        raise FileNotFoundError(f"Source video not found: {source_path}")
    if not output_path.exists():
        raise FileNotFoundError(f"Output video not found: {output_path}")

    evidence_root = Path(evidence_dir) if evidence_dir else output_path.parent / "qa_evidence"
    evidence_root.mkdir(parents=True, exist_ok=True)
    source_meta = _probe_meta(source_path, ffprobe_path)
    output_meta = _probe_meta(output_path, ffprobe_path)

    sample_times = _sample_times(source_meta.duration, DEFAULT_SAMPLE_COUNT)
    source_frames = _extract_frames(source_path, sample_times, evidence_root / "source_frames", ffmpeg_path)
    output_frames = _extract_frames(output_path, sample_times, evidence_root / "output_frames", ffmpeg_path)
    crop_paths = _write_comparison_crops(source_frames, output_frames, source_meta, evidence_root / "crops")
    _write_waveform(source_path, evidence_root / "source_waveform.png", ffmpeg_path)
    _write_waveform(output_path, evidence_root / "output_waveform.png", ffmpeg_path)

    duration_diff = abs(float(output_meta.duration) - float(source_meta.duration))
    resolution_match = output_meta.width == source_meta.width and output_meta.height == source_meta.height
    fps_match = abs(output_meta.fps - source_meta.fps) <= 0.25
    black_frame_ratio = _black_frame_ratio(output_frames)
    source_volume = _detect_volume(source_path, ffmpeg_path)
    output_volume = _detect_volume(output_path, ffmpeg_path)

    ass_path = (
        _resolve_optional_path(subtitle_ass)
        or _preferred_output_artifact(output_path.parent, "render.ass")
        or _find_first(evidence_root, "*.ass")
        or _find_first(output_path.parent, "*.ass")
    )
    voice_timeline_path = (
        _resolve_optional_path(voice_timeline)
        or _preferred_output_artifact(output_path.parent, "voice_timeline.json")
        or _find_first(evidence_root, "voice_timeline.json")
        or _find_first(output_path.parent, "voice_timeline.json")
    )
    text_region_timeline_path = _resolve_optional_path(text_region_timeline)
    subtitle_events = _parse_ass_events(ass_path) if ass_path else []
    if _has_no_detected_source_text(text_region_timeline_path):
        subtitle_original_removed_score = 100.0
    elif text_region_timeline_path:
        timeline_score = _score_original_removed_from_timeline(
            source_path,
            output_path,
            source_meta,
            text_region_timeline_path,
            evidence_root / "text_region_crops",
            ffmpeg_path,
        )
        subtitle_original_removed_score = timeline_score if timeline_score is not None else _score_original_removed(source_frames, output_frames, source_meta, crop_paths)
    else:
        subtitle_original_removed_score = _score_original_removed(source_frames, output_frames, source_meta, crop_paths)
    target_subtitle_visible_score = _score_target_subtitle_visible(
        output_path,
        output_meta,
        subtitle_events,
        evidence_root / "subtitle_visibility",
        ffmpeg_path,
    )
    subtitle_sync_score = _score_subtitle_sync(subtitle_events, output_meta.duration)
    audio_sync_score = _score_audio_sync(
        output_meta,
        output_volume,
        source_volume,
        voice_timeline_path,
    )
    render_quality_score = _score_render_quality(
        source_meta,
        output_meta,
        duration_diff,
        black_frame_ratio,
        output_volume,
    )
    metadata_score = _metadata_score(duration_diff, resolution_match, fps_match, output_meta.has_audio, black_frame_ratio)
    total_score = _weighted_score(
        {
            "metadata": metadata_score,
            "subtitle_original_removed": subtitle_original_removed_score,
            "target_subtitle_visible": target_subtitle_visible_score,
            "subtitle_sync": subtitle_sync_score,
            "audio_sync": audio_sync_score,
            "render_quality": render_quality_score,
        }
    )
    blocking_errors = _blocking_errors(
        duration_diff=duration_diff,
        resolution_match=resolution_match,
        fps_match=fps_match,
        audio_exists=output_meta.has_audio,
        black_frame_ratio=black_frame_ratio,
        subtitle_original_removed_score=subtitle_original_removed_score,
        target_subtitle_visible_score=target_subtitle_visible_score,
        subtitle_sync_score=subtitle_sync_score,
        audio_sync_score=audio_sync_score,
        total_score=total_score,
    )

    report = {
        "source": str(source_path),
        "output": str(output_path),
        "source_metadata": asdict(source_meta),
        "output_metadata": asdict(output_meta),
        "duration_diff_seconds": round(duration_diff, 3),
        "resolution_match": resolution_match,
        "fps_match": fps_match,
        "audio_exists": output_meta.has_audio,
        "black_frame_ratio": round(float(black_frame_ratio), 5),
        "subtitle_original_removed_score": round(float(subtitle_original_removed_score), 2),
        "target_subtitle_visible_score": round(float(target_subtitle_visible_score), 2),
        "subtitle_sync_score": round(float(subtitle_sync_score), 2),
        "audio_sync_score": round(float(audio_sync_score), 2),
        "render_quality_score": round(float(render_quality_score), 2),
        "total_score": round(float(total_score), 2),
        "blocking_errors": blocking_errors,
        "audio_analysis": {
            "source": source_volume,
            "output": output_volume,
        },
        "evidence": {
            "root": str(evidence_root),
            "source_frames": [str(path) for path in source_frames],
            "output_frames": [str(path) for path in output_frames],
            "crops": crop_paths,
            "source_waveform": str(evidence_root / "source_waveform.png"),
            "output_waveform": str(evidence_root / "output_waveform.png"),
            "subtitle_ass": str(ass_path) if ass_path else "",
            "voice_timeline": str(voice_timeline_path) if voice_timeline_path else "",
            "text_region_timeline": str(text_region_timeline_path) if text_region_timeline_path else "",
        },
    }

    json_path = Path(report_json) if report_json else output_path.parent / "eval_report.json"
    md_path = Path(report_md) if report_md else output_path.parent / "eval_report.md"
    json_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(_format_markdown_report(report), encoding="utf-8")
    return report


def _probe_meta(path: Path, ffprobe_path: str) -> VideoMeta:
    data = _probe_json(path, ffprobe_path)
    streams = data.get("streams") or []
    format_data = data.get("format") or {}
    video_stream = next((item for item in streams if item.get("codec_type") == "video"), {})
    audio_stream = next((item for item in streams if item.get("codec_type") == "audio"), {})
    duration = _float(format_data.get("duration")) or _float(video_stream.get("duration")) or _float(audio_stream.get("duration"))
    fps = _parse_fps(video_stream.get("avg_frame_rate") or video_stream.get("r_frame_rate") or "0/0")
    return VideoMeta(
        path=str(path),
        duration=float(duration or 0.0),
        width=int(video_stream.get("width") or 0),
        height=int(video_stream.get("height") or 0),
        fps=float(fps or 0.0),
        bitrate=int(_float(format_data.get("bit_rate")) or _float(video_stream.get("bit_rate")) or 0),
        has_audio=bool(audio_stream),
        audio_bitrate=int(_float(audio_stream.get("bit_rate")) or 0),
    )


def _probe_json(path: Path, ffprobe_path: str) -> dict[str, Any]:
    completed = subprocess.run(
        [ffprobe_path, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError((completed.stderr or completed.stdout).strip())
    return json.loads(completed.stdout or "{}")


def _sample_times(duration: float, count: int) -> list[float]:
    if duration <= 0:
        return [0.0]
    anchors = [0.6, 3.5, 5.5, 12.0, 23.0, 36.0, 45.0, 60.0, 74.0, 90.0, 104.0, 118.0, max(0.0, duration - 3.0)]
    dynamic = [duration * (index + 1) / (count + 1) for index in range(count)]
    values = sorted({round(min(max(value, 0.0), max(0.0, duration - 0.2)), 2) for value in anchors + dynamic})
    if len(values) > 20:
        step = max(1, math.floor(len(values) / 20))
        values = values[::step][:20]
    return values


def _extract_frames(video_path: Path, times: list[float], output_dir: Path, ffmpeg_path: str) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    frame_paths: list[Path] = []
    for index, timestamp in enumerate(times, start=1):
        frame_path = output_dir / f"frame_{index:03d}_{timestamp:07.2f}.jpg"
        if not frame_path.exists() or frame_path.stat().st_size <= 128:
            subprocess.run(
                [
                    ffmpeg_path,
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-ss",
                    f"{timestamp:.3f}",
                    "-i",
                    str(video_path),
                    "-frames:v",
                    "1",
                    "-q:v",
                    "2",
                    str(frame_path),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
        if frame_path.exists() and frame_path.stat().st_size > 128:
            frame_paths.append(frame_path)
    return frame_paths


def _write_comparison_crops(
    source_frames: list[Path],
    output_frames: list[Path],
    meta: VideoMeta,
    crop_dir: Path,
) -> list[dict[str, str]]:
    crop_dir.mkdir(parents=True, exist_ok=True)
    output_by_time = {_time_key(path): path for path in output_frames}
    written: list[dict[str, str]] = []
    for source_frame in source_frames:
        time_key = _time_key(source_frame)
        output_frame = output_by_time.get(time_key)
        if not output_frame:
            continue
        timestamp = _timestamp_from_frame_name(source_frame)
        for name, box in _regions_for_time(timestamp, meta.width, meta.height):
            source_crop = _crop_image(source_frame, box)
            output_crop = _crop_image(output_frame, box)
            if source_crop is None or output_crop is None:
                continue
            source_crop_path = crop_dir / f"{time_key}_{name}_source.jpg"
            output_crop_path = crop_dir / f"{time_key}_{name}_output.jpg"
            cv2.imwrite(str(source_crop_path), source_crop)
            cv2.imwrite(str(output_crop_path), output_crop)
            written.append(
                {
                    "time": f"{timestamp:.2f}",
                    "region": name,
                    "source": str(source_crop_path),
                    "output": str(output_crop_path),
                }
            )
    return written


def _regions_for_time(timestamp: float, width: int, height: int) -> list[tuple[str, tuple[int, int, int, int]]]:
    regions: list[tuple[str, tuple[int, int, int, int]]] = []
    if timestamp <= 3.5:
        regions.append(("intro_title", _box(width, height, 0.20, 0.15, 0.62, 0.64)))
    if 3.0 <= timestamp <= 18.0:
        regions.append(("right_vertical_text", _box(width, height, 0.80, 0.02, 0.15, 0.46)))
    if 3.0 <= timestamp <= 54.5 or 61.0 <= timestamp <= 128.5:
        regions.append(("bottom_subtitle_band", _box(width, height, 0.18, 0.80, 0.66, 0.16)))
    if 56.0 <= timestamp <= 61.5:
        regions.append(("center_overlay_text", _box(width, height, 0.20, 0.38, 0.62, 0.35)))
    if timestamp >= 127.5:
        regions.append(("end_title", _box(width, height, 0.12, 0.42, 0.76, 0.50)))
    return regions


def _box(width: int, height: int, x: float, y: float, w: float, h: float) -> tuple[int, int, int, int]:
    return (
        max(0, int(round(width * x))),
        max(0, int(round(height * y))),
        max(1, int(round(width * w))),
        max(1, int(round(height * h))),
    )


def _crop_image(path: Path, box: tuple[int, int, int, int]):
    if cv2 is None:
        return None
    image = cv2.imread(str(path))
    if image is None:
        return None
    x, y, w, h = box
    return image[y : min(y + h, image.shape[0]), x : min(x + w, image.shape[1])]


def _score_original_removed(
    source_frames: list[Path],
    output_frames: list[Path],
    meta: VideoMeta,
    crop_paths: list[dict[str, str]],
) -> float:
    del source_frames, output_frames, meta
    if cv2 is None or np is None:
        return 0.0
    scores: list[float] = []
    for item in crop_paths:
        source_crop = cv2.imread(item["source"], cv2.IMREAD_GRAYSCALE)
        output_crop = cv2.imread(item["output"], cv2.IMREAD_GRAYSCALE)
        if source_crop is None or output_crop is None or source_crop.size == 0 or output_crop.size == 0:
            continue
        score = _removed_crop_score(source_crop, output_crop)
        if score is not None:
            scores.append(score)
    if not scores:
        return 50.0
    ordered = sorted(scores)
    trimmed = ordered[max(0, len(ordered) // 10) :]
    return _clamp(sum(trimmed) / len(trimmed), 0.0, 100.0)


def _has_no_detected_source_text(path: Path | None) -> bool:
    if not path or not path.exists():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return False
    timeline = data.get("timeline") if isinstance(data, dict) else None
    timeline_count = data.get("timeline_count") if isinstance(data, dict) else None
    if isinstance(timeline_count, int):
        return timeline_count <= 0
    if isinstance(timeline, list):
        return len(timeline) <= 0
    return False


def _score_original_removed_from_timeline(
    source_path: Path,
    output_path: Path,
    meta: VideoMeta,
    timeline_path: Path,
    evidence_dir: Path,
    ffmpeg_path: str,
) -> float | None:
    try:
        data = json.loads(timeline_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    entries = data.get("timeline") if isinstance(data, dict) else None
    if not isinstance(entries, list) or not entries:
        return None
    evidence_dir.mkdir(parents=True, exist_ok=True)
    crop_paths: list[dict[str, str]] = []
    for index, item in enumerate(entries[:24], start=1):
        if not isinstance(item, dict):
            continue
        start = _float(item.get("start_time") or item.get("timestamp"))
        end = _float(item.get("end_time") or item.get("timestamp") or start)
        timestamp = max(0.0, min(meta.duration - 0.05, (start + max(start, end)) / 2.0))
        bbox = item.get("bbox") or item.get("bbox_union") or {}
        if not isinstance(bbox, dict):
            continue
        x = int(_float(bbox.get("x")))
        y = int(_float(bbox.get("y")))
        w = int(_float(bbox.get("w") or bbox.get("width")))
        h = int(_float(bbox.get("h") or bbox.get("height")))
        if w <= 1 or h <= 1:
            continue
        source_frames = _extract_frames(source_path, [timestamp], evidence_dir / "source_frames", ffmpeg_path)
        output_frames = _extract_frames(output_path, [timestamp], evidence_dir / "output_frames", ffmpeg_path)
        if not source_frames or not output_frames:
            continue
        pad = max(4, min(20, int(max(w, h) * 0.08)))
        box = (
            max(0, x - pad),
            max(0, y - pad),
            min(meta.width - max(0, x - pad), w + pad * 2),
            min(meta.height - max(0, y - pad), h + pad * 2),
        )
        source_crop = _crop_image(source_frames[0], box)
        output_crop = _crop_image(output_frames[0], box)
        if source_crop is None or output_crop is None:
            continue
        source_crop_path = evidence_dir / f"region_{index:03d}_{timestamp:07.2f}_source.jpg"
        output_crop_path = evidence_dir / f"region_{index:03d}_{timestamp:07.2f}_output.jpg"
        cv2.imwrite(str(source_crop_path), source_crop)
        cv2.imwrite(str(output_crop_path), output_crop)
        crop_paths.append({"source": str(source_crop_path), "output": str(output_crop_path)})
    if not crop_paths:
        return None
    return _score_original_removed([], [], meta, crop_paths)


def _removed_crop_score(source_gray, output_gray) -> float | None:
    source_gray = cv2.resize(source_gray, (360, max(64, int(source_gray.shape[0] * 360 / max(source_gray.shape[1], 1)))))
    output_gray = cv2.resize(output_gray, (source_gray.shape[1], source_gray.shape[0]))
    source_edges = cv2.Canny(source_gray, 70, 160).astype("float32") / 255.0
    output_edges = cv2.Canny(output_gray, 70, 160).astype("float32") / 255.0
    source_density = float(source_edges.mean())
    if source_density < 0.006:
        return None
    denom = math.sqrt(float((source_edges * source_edges).sum()) * float((output_edges * output_edges).sum())) + 1e-6
    similarity = float((source_edges * output_edges).sum()) / denom
    source_lap = float(cv2.Laplacian(source_gray, cv2.CV_64F).var()) + 1e-6
    output_lap = float(cv2.Laplacian(output_gray, cv2.CV_64F).var())
    blur_reduction = 1.0 - min(1.0, output_lap / source_lap)
    mean_diff = float(np.mean(cv2.absdiff(source_gray, output_gray))) / 255.0
    score = (1.0 - similarity) * 112.0 + blur_reduction * 16.0 + min(0.18, mean_diff) * 55.0
    return _clamp(score, 0.0, 100.0)


def _score_target_subtitle_visible(
    output_path: Path,
    meta: VideoMeta,
    events: list[dict[str, Any]],
    evidence_dir: Path,
    ffmpeg_path: str,
) -> float:
    if cv2 is None or np is None:
        return 0.0
    if not events:
        return 65.0
    evidence_dir.mkdir(parents=True, exist_ok=True)
    candidates = _representative_events(events, limit=16)
    scores: list[float] = []
    for index, event in enumerate(candidates, start=1):
        timestamp = (float(event["start"]) + float(event["end"])) / 2.0
        frame = _extract_frames(output_path, [timestamp], evidence_dir / "frames", ffmpeg_path)
        if not frame:
            continue
        image = cv2.imread(str(frame[0]), cv2.IMREAD_GRAYSCALE)
        if image is None:
            continue
        if str(event.get("style") or "").lower() in {"title", "endtitle"}:
            crop = image[int(meta.height * 0.20) : int(meta.height * 0.86), int(meta.width * 0.10) : int(meta.width * 0.90)]
        else:
            crop = image[int(meta.height * 0.70) : int(meta.height * 0.98), int(meta.width * 0.08) : int(meta.width * 0.92)]
        crop_path = evidence_dir / f"subtitle_crop_{index:03d}_{timestamp:07.2f}.jpg"
        cv2.imwrite(str(crop_path), crop)
        scores.append(_subtitle_visibility_score(crop))
    if not scores:
        return 55.0
    return _clamp(sum(scores) / len(scores), 0.0, 100.0)


def _subtitle_visibility_score(gray_crop) -> float:
    if gray_crop.size == 0:
        return 0.0
    edges = cv2.Canny(gray_crop, 60, 150)
    bright = gray_crop > 178
    very_bright = gray_crop > 210
    text_like = np.logical_and(bright, edges > 0)
    bright_density = float(bright.mean())
    very_bright_density = float(very_bright.mean())
    edge_density = float((edges > 0).mean())
    contrast = min(1.0, float(gray_crop.std()) / 70.0)
    score = text_like.mean() * 9000.0 + bright_density * 1100.0 + very_bright_density * 1300.0 + edge_density * 900.0 + contrast * 12.0
    return _clamp(score, 0.0, 100.0)


def _score_subtitle_sync(events: list[dict[str, Any]], duration: float) -> float:
    if not events:
        return 0.0
    penalties = 0.0
    sorted_events = sorted(events, key=lambda item: (float(item["start"]), float(item["end"])))
    previous_end = -1.0
    default_count = 0
    for event in sorted_events:
        start = float(event["start"])
        end = float(event["end"])
        text = str(event.get("text") or "")
        event_duration = max(0.0, end - start)
        if end <= start:
            penalties += 12.0
        if start < -0.05 or end > duration + 0.5:
            penalties += 8.0
        if start < previous_end - 0.08:
            penalties += min(8.0, (previous_end - start) * 3.0)
        if event_duration < 0.55:
            penalties += 3.0
        if event_duration > 6.5 and str(event.get("style") or "").lower() not in {"endtitle"}:
            penalties += 4.0
        words = len(re.findall(r"\w+", text, flags=re.UNICODE))
        if event_duration > 0 and words / event_duration > 5.2:
            penalties += 4.0
        previous_end = max(previous_end, end)
        style_name = str(event.get("style") or "").lower()
        if style_name not in {"title", "endtitle"}:
            default_count += 1
    expected_default_count = min(12, max(1, int(max(1.0, duration) / 6.0)))
    if default_count < expected_default_count:
        penalties += 12.0
    return _clamp(100.0 - penalties, 0.0, 100.0)


def _score_audio_sync(
    output_meta: VideoMeta,
    output_volume: dict[str, float | None],
    source_volume: dict[str, float | None],
    voice_timeline_path: Path | None,
) -> float:
    if not output_meta.has_audio:
        return 0.0
    score = 82.0
    mean_volume = output_volume.get("mean_volume_db")
    source_mean = source_volume.get("mean_volume_db")
    if mean_volume is not None:
        if -22.0 <= float(mean_volume) <= -10.0:
            score += 8.0
        elif float(mean_volume) < -24.0:
            score -= min(20.0, abs(float(mean_volume) + 18.0) * 2.0)
        elif float(mean_volume) > -7.0:
            score -= 8.0
    if mean_volume is not None and source_mean is not None and float(mean_volume) < float(source_mean) - 9.5:
        score -= 10.0
    if voice_timeline_path and voice_timeline_path.exists():
        try:
            data = json.loads(voice_timeline_path.read_text(encoding="utf-8"))
            summary = data.get("summary") or {}
            segments = data.get("segments") or []
            total = int(summary.get("segment_count") or len(segments) or 0)
            success = int(summary.get("success_count") or sum(1 for item in segments if item.get("status") == "ok"))
            if total > 0:
                score += 8.0 * (success / total)
            long_items = [
                item
                for item in segments
                if float(item.get("final_duration") or 0.0) > float(item.get("duration") or 0.0) + 0.18
            ]
            score -= min(12.0, len(long_items) * 1.2)
            speed_values = [float(item.get("speed_factor") or 1.0) for item in segments]
            if speed_values and max(speed_values) > 1.55:
                score -= min(10.0, (max(speed_values) - 1.55) * 16.0)
        except Exception:
            score -= 4.0
    return _clamp(score, 0.0, 100.0)


def _score_render_quality(
    source_meta: VideoMeta,
    output_meta: VideoMeta,
    duration_diff: float,
    black_frame_ratio: float,
    output_volume: dict[str, float | None],
) -> float:
    score = 100.0
    if source_meta.width != output_meta.width or source_meta.height != output_meta.height:
        score -= 24.0
    if abs(source_meta.fps - output_meta.fps) > 0.25:
        score -= 12.0
    if duration_diff > 0.3:
        score -= min(24.0, duration_diff * 18.0)
    if black_frame_ratio > 0:
        score -= min(35.0, black_frame_ratio * 1800.0)
    if source_meta.bitrate and output_meta.bitrate and output_meta.bitrate < source_meta.bitrate * 0.72:
        score -= 8.0
    max_volume = output_volume.get("max_volume_db")
    if max_volume is not None and float(max_volume) > -0.1:
        score -= 4.0
    return _clamp(score, 0.0, 100.0)


def _metadata_score(duration_diff: float, resolution_match: bool, fps_match: bool, audio_exists: bool, black_frame_ratio: float) -> float:
    score = 100.0
    if duration_diff > 0.3:
        score -= min(35.0, duration_diff * 20.0)
    if not resolution_match:
        score -= 25.0
    if not fps_match:
        score -= 15.0
    if not audio_exists:
        score -= 30.0
    if black_frame_ratio >= 0.01:
        score -= 25.0
    return _clamp(score, 0.0, 100.0)


def _weighted_score(scores: dict[str, float]) -> float:
    weights = {
        "metadata": 0.10,
        "subtitle_original_removed": 0.23,
        "target_subtitle_visible": 0.18,
        "subtitle_sync": 0.14,
        "audio_sync": 0.15,
        "render_quality": 0.20,
    }
    return _clamp(sum(scores[name] * weight for name, weight in weights.items()), 0.0, 100.0)


def _blocking_errors(**values: Any) -> list[str]:
    errors: list[str] = []
    if values["duration_diff"] > 0.3:
        errors.append(f"duration_diff_seconds > 0.3 ({values['duration_diff']:.3f})")
    if not values["resolution_match"]:
        errors.append("resolution_match is false")
    if not values["fps_match"]:
        errors.append("fps_match is false")
    if not values["audio_exists"]:
        errors.append("audio_exists is false")
    if values["black_frame_ratio"] >= 0.01:
        errors.append(f"black_frame_ratio >= 0.01 ({values['black_frame_ratio']:.5f})")
    if values["subtitle_original_removed_score"] < 90:
        errors.append(f"subtitle_original_removed_score < 90 ({values['subtitle_original_removed_score']:.2f})")
    if values["target_subtitle_visible_score"] < 90:
        errors.append(f"target_subtitle_visible_score < 90 ({values['target_subtitle_visible_score']:.2f})")
    if values["subtitle_sync_score"] < 90:
        errors.append(f"subtitle_sync_score < 90 ({values['subtitle_sync_score']:.2f})")
    if values["audio_sync_score"] < 90:
        errors.append(f"audio_sync_score < 90 ({values['audio_sync_score']:.2f})")
    if values["total_score"] < 95:
        errors.append(f"total_score < 95 ({values['total_score']:.2f})")
    return errors


def _black_frame_ratio(frame_paths: list[Path]) -> float:
    if cv2 is None or not frame_paths:
        return 1.0
    black = 0
    for path in frame_paths:
        image = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        if image is None:
            continue
        if float(image.mean()) < 8.0 and float(image.std()) < 5.0:
            black += 1
    return black / max(1, len(frame_paths))


def _detect_volume(path: Path, ffmpeg_path: str) -> dict[str, float | None]:
    sink = "NUL" if os.name == "nt" else "/dev/null"
    completed = subprocess.run(
        [ffmpeg_path, "-hide_banner", "-i", str(path), "-af", "volumedetect", "-f", "null", sink],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    text = f"{completed.stdout}\n{completed.stderr}"
    mean_match = re.search(r"mean_volume:\s*(-?[0-9.]+)\s*dB", text)
    max_match = re.search(r"max_volume:\s*(-?[0-9.]+)\s*dB", text)
    return {
        "mean_volume_db": float(mean_match.group(1)) if mean_match else None,
        "max_volume_db": float(max_match.group(1)) if max_match else None,
    }


def _write_waveform(video_path: Path, output_path: Path, ffmpeg_path: str) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.exists() and output_path.stat().st_size > 128:
        return
    subprocess.run(
        [
            ffmpeg_path,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(video_path),
            "-filter_complex",
            "aformat=channel_layouts=mono,showwavespic=s=1280x240:colors=0x3b82f6",
            "-frames:v",
            "1",
            str(output_path),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _parse_ass_events(path: Path | None) -> list[dict[str, Any]]:
    if not path or not path.exists():
        return []
    events: list[dict[str, Any]] = []
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line.startswith("Dialogue:"):
            continue
        payload = line.split(":", 1)[1].strip()
        parts = payload.split(",", 9)
        if len(parts) < 10:
            continue
        try:
            start = _ass_time_to_seconds(parts[1])
            end = _ass_time_to_seconds(parts[2])
        except ValueError:
            continue
        text = parts[9].replace("\\N", " ").replace("\\n", " ").strip()
        events.append({"start": start, "end": end, "style": parts[3].strip(), "text": text})
    return events


def _representative_events(events: list[dict[str, Any]], *, limit: int) -> list[dict[str, Any]]:
    if len(events) <= limit:
        return events
    default = [event for event in events if str(event.get("style") or "").lower() == "default"]
    title = [event for event in events if str(event.get("style") or "").lower() in {"title", "endtitle"}]
    pool = default or events
    step = max(1, len(pool) // max(1, limit - len(title)))
    selected = title + pool[::step]
    return sorted(selected[:limit], key=lambda item: item["start"])


def _format_markdown_report(report: dict[str, Any]) -> str:
    errors = report.get("blocking_errors") or []
    error_text = "\n".join(f"- {item}" for item in errors) if errors else "- None"
    return "\n".join(
        [
            "# Video QA Report",
            "",
            f"- Source: `{report['source']}`",
            f"- Output: `{report['output']}`",
            f"- Total score: **{report['total_score']} / 100**",
            f"- Duration diff: {report['duration_diff_seconds']}s",
            f"- Resolution match: {report['resolution_match']}",
            f"- FPS match: {report['fps_match']}",
            f"- Audio exists: {report['audio_exists']}",
            f"- Black frame ratio: {report['black_frame_ratio']}",
            f"- Original subtitle removed: {report['subtitle_original_removed_score']}",
            f"- Vietnamese subtitle visible: {report['target_subtitle_visible_score']}",
            f"- Subtitle sync: {report['subtitle_sync_score']}",
            f"- Audio sync: {report['audio_sync_score']}",
            f"- Render quality: {report['render_quality_score']}",
            "",
            "## Blocking Errors",
            "",
            error_text,
            "",
            "## Evidence",
            "",
            f"- Folder: `{report['evidence']['root']}`",
            f"- Subtitle ASS: `{report['evidence'].get('subtitle_ass', '')}`",
            f"- Voice timeline: `{report['evidence'].get('voice_timeline', '')}`",
        ]
    )


def _find_first(root: Path, pattern: str) -> Path | None:
    if not root.exists():
        return None
    matches = sorted(root.rglob(pattern))
    return matches[0] if matches else None


def _preferred_output_artifact(root: Path, name: str) -> Path | None:
    path = root / name
    return path if path.exists() else None


def _resolve_optional_path(value: str | Path | None) -> Path | None:
    if not value:
        return None
    path = Path(value)
    return path if path.exists() else None


def _timestamp_from_frame_name(path: Path) -> float:
    match = re.search(r"_([0-9]{3,}\.[0-9]{2})\.jpg$", path.name)
    return float(match.group(1)) if match else 0.0


def _time_key(path: Path) -> str:
    match = re.search(r"frame_\d+_([0-9.]+)\.jpg$", path.name)
    return match.group(1).replace(".", "_") if match else path.stem


def _ass_time_to_seconds(value: str) -> float:
    parts = value.strip().split(":")
    if len(parts) != 3:
        raise ValueError(value)
    hours = int(parts[0])
    minutes = int(parts[1])
    seconds = float(parts[2])
    return hours * 3600 + minutes * 60 + seconds


def _parse_fps(value: str) -> float:
    raw = str(value or "0/0")
    if "/" in raw:
        numerator, denominator = raw.split("/", 1)
        denominator_value = float(denominator or 0)
        if denominator_value == 0:
            return 0.0
        return float(numerator or 0) / denominator_value
    return float(raw or 0)


def _float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _clamp(value: float, minimum: float, maximum: float) -> float:
    return max(minimum, min(maximum, float(value)))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Evaluate rendered video output against the source video.")
    parser.add_argument("--source", required=True, help="Source/original video path.")
    parser.add_argument("--output", required=True, help="Rendered output video path.")
    parser.add_argument("--report-json", default="", help="Path to eval_report.json.")
    parser.add_argument("--report-md", default="", help="Path to eval_report.md.")
    parser.add_argument("--evidence-dir", default="", help="Directory for sampled frames/crops/waveforms.")
    parser.add_argument("--subtitle-ass", default="", help="Optional ASS subtitle file used for the render.")
    parser.add_argument("--voice-timeline", default="", help="Optional TTS voice_timeline.json used for the render.")
    parser.add_argument("--text-region-timeline", default="", help="Optional text_region_timeline.json from OCR/text processing.")
    parser.add_argument("--ffmpeg", default=shutil.which("ffmpeg") or "ffmpeg")
    parser.add_argument("--ffprobe", default=shutil.which("ffprobe") or "ffprobe")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    report = evaluate_video(
        args.source,
        args.output,
        report_json=args.report_json or None,
        report_md=args.report_md or None,
        evidence_dir=args.evidence_dir or None,
        subtitle_ass=args.subtitle_ass or None,
        voice_timeline=args.voice_timeline or None,
        text_region_timeline=args.text_region_timeline or None,
        ffmpeg_path=args.ffmpeg,
        ffprobe_path=args.ffprobe,
    )
    print(json.dumps({"total_score": report["total_score"], "blocking_errors": report["blocking_errors"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
