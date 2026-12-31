from __future__ import annotations

import logging
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from threading import Event

from app.core.media_probe import MediaInfo, MediaProbe
from app.core.render.ffmpeg_builder import video_encoder_quality_args
from app.core.renderer import RenderProgress, parse_ffmpeg_time_seconds
from app.core.services.process_control import (
    cleanup_partial_file,
    new_process_group_popen_kwargs,
    terminate_process_tree,
)

logger = logging.getLogger("ai_video_factory.merger")
MERGE_FFMPEG_LOG_PATH = Path(__file__).resolve().parents[2] / "logs" / "ffmpeg_merge.log"


@dataclass(slots=True)
class MergeOptions:
    prefer_copy: bool = True
    force_reencode: bool = False
    ratio: str = "source"
    resolution: str = "source"
    fps: float = 0.0
    encoder: str = "libx264"
    video_bitrate: str = ""
    audio_bitrate: str = "192k"
    ffmpeg_preset: str = "medium"
    crf: int = 20
    transition: str = "none"
    transition_duration: float = 0.5
    audio_sample_rate: int = 48000


@dataclass(slots=True)
class MergeAnalysis:
    can_copy: bool
    mode: str
    reason: str
    total_duration: float
    reference: dict[str, object]


class VideoMerger:
    def __init__(self, ffmpeg_path: str = "ffmpeg", ffprobe_path: str | None = None):
        self.ffmpeg_path = ffmpeg_path
        self.ffprobe_path = ffprobe_path or _ffprobe_for_ffmpeg(ffmpeg_path)
        self._process: subprocess.Popen | None = None

    def probe_videos(self, video_paths: list[str]) -> list[MediaInfo]:
        if not video_paths:
            raise ValueError("Cần ít nhất một video.")
        probe = MediaProbe(self.ffprobe_path)
        infos: list[MediaInfo] = []
        for path in video_paths:
            source = Path(path)
            if not source.exists() or not source.is_file():
                raise FileNotFoundError(f"Không tìm thấy video: {path}")
            info = probe.probe(str(source))
            if not info.has_video:
                raise RuntimeError(f"File không có stream video hợp lệ: {path}")
            infos.append(info)
        return infos

    def analyze(self, video_paths: list[str]) -> MergeAnalysis:
        return self.analyze_infos(self.probe_videos(video_paths))

    def analyze_infos(self, infos: list[MediaInfo]) -> MergeAnalysis:
        if len(infos) < 2:
            return MergeAnalysis(
                False, "reencode", "Cần ít nhất 2 video để ghép.", sum(info.duration for info in infos), {}
            )
        first = infos[0]
        reference = _copy_signature(first)
        incompatible: list[str] = []
        for index, info in enumerate(infos[1:], start=2):
            signature = _copy_signature(info)
            if signature != reference:
                incompatible.append(f"clip {index} khác codec/resolution/fps/audio")
        if not _mp4_copy_safe(first):
            incompatible.append("codec hiện tại không an toàn để copy thẳng sang MP4")
        for info in infos[1:]:
            if not _mp4_copy_safe(info):
                incompatible.append("có clip dùng codec không an toàn để copy thẳng sang MP4")
                break
        total = sum(max(0.0, info.duration) for info in infos)
        if incompatible:
            return MergeAnalysis(False, "reencode", "; ".join(dict.fromkeys(incompatible)), total, reference)
        return MergeAnalysis(
            True, "copy", "Tất cả clip cùng codec/resolution/fps/audio, có thể concat copy.", total, reference
        )

    def merge(
        self,
        video_paths: list[str],
        output_path: str,
        *,
        reencode: bool = False,
        options: MergeOptions | None = None,
        cancel_event: Event | None = None,
        on_log: Callable[[str], None] | None = None,
        on_progress: Callable[[RenderProgress], None] | None = None,
    ) -> str:
        options = options or MergeOptions(force_reencode=reencode)
        if reencode:
            options.force_reencode = True
        infos = self.probe_videos(video_paths)
        if len(infos) < 2:
            raise ValueError("Cần ít nhất 2 video để ghép.")
        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        analysis = self.analyze_infos(infos)
        transition_enabled = (options.transition or "none").lower() != "none"
        use_copy = bool(
            options.prefer_copy and analysis.can_copy and not options.force_reencode and not transition_enabled
        )
        mode = "concat copy" if use_copy else "re-encode"
        self._log(on_log, f"Merge Video: ghép {len(video_paths)} file, chế độ {mode}.")
        self._log(on_log, f"Merge Video: {analysis.reason}")
        if transition_enabled and len(video_paths) > 20:
            raise RuntimeError("Fade transition đang giới hạn tối đa 20 clip để filter_complex không quá nặng.")
        if use_copy:
            return self._merge_copy(
                video_paths, str(output), infos=infos, cancel_event=cancel_event, on_log=on_log, on_progress=on_progress
            )
        return self._merge_reencode(
            video_paths,
            str(output),
            infos=infos,
            options=options,
            cancel_event=cancel_event,
            on_log=on_log,
            on_progress=on_progress,
        )

    def normalize_inputs(
        self,
        video_paths: list[str],
        output_dir: str,
        *,
        options: MergeOptions | None = None,
        cancel_event: Event | None = None,
        on_log: Callable[[str], None] | None = None,
        on_progress: Callable[[RenderProgress], None] | None = None,
    ) -> list[str]:
        options = options or MergeOptions(force_reencode=True)
        infos = self.probe_videos(video_paths)
        output_root = Path(output_dir)
        output_root.mkdir(parents=True, exist_ok=True)
        target_width, target_height, target_fps = _target_video_format(infos, options)
        outputs: list[str] = []
        total_duration = sum(max(info.duration, 0.1) for info in infos)
        completed_duration = 0.0
        started = time.monotonic()
        for index, (path, info) in enumerate(zip(video_paths, infos, strict=True), start=1):
            self._check_cancel(cancel_event)
            output_path = output_root / f"normalized_{index:03d}_{_safe_name(Path(path).stem)}.mp4"
            command = self._build_normalize_command(
                path, str(output_path), info, options, target_width, target_height, target_fps
            )
            self._log(on_log, f"Chuẩn hoá clip {index}/{len(video_paths)}: {Path(path).name}")

            def _progress(progress: RenderProgress, base=completed_duration, info=info) -> None:
                if not on_progress:
                    return
                rendered = min(max(progress.rendered_seconds, 0.0), max(info.duration, 0.1))
                percent = int(((base + rendered) / max(total_duration, 0.1)) * 100)
                elapsed = time.monotonic() - started
                eta = (elapsed / max(percent, 1)) * (100 - percent) if percent > 0 else None
                on_progress(RenderProgress(min(99, percent), elapsed, eta, base + rendered, f"Chuẩn hoá: {percent}%"))

            self._run_ffmpeg(
                command,
                expected_duration=max(info.duration, 0.1),
                cancel_event=cancel_event,
                on_log=on_log,
                on_progress=_progress,
                stage="Chuẩn hoá",
            )
            outputs.append(str(output_path))
            completed_duration += max(info.duration, 0.1)
        if on_progress:
            elapsed = time.monotonic() - started
            on_progress(RenderProgress(100, elapsed, 0.0, total_duration, "Chuẩn hoá hoàn tất"))
        return outputs

    def cancel(self) -> None:
        # Capture into a local: the worker thread may set self._process = None
        # concurrently (in its finally block), so reading the attribute twice
        # could otherwise raise AttributeError on a None dereference.
        process = self._process
        if process is not None and process.poll() is None:
            # Hạ cả cây tiến trình con để không còn ffmpeg mồ côi sau khi hủy.
            terminate_process_tree(process)

    def _merge_copy(
        self,
        video_paths: list[str],
        output_path: str,
        *,
        infos: list[MediaInfo],
        cancel_event: Event | None,
        on_log: Callable[[str], None] | None,
        on_progress: Callable[[RenderProgress], None] | None,
    ) -> str:
        total_duration = sum(max(0.0, info.duration) for info in infos)
        list_path = ""
        try:
            with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as handle:
                list_path = handle.name
                for path in video_paths:
                    handle.write(f"file '{_concat_escape(Path(path).resolve())}'\n")
            command = [
                self.ffmpeg_path,
                "-y",
                "-hide_banner",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                list_path,
                "-c",
                "copy",
                "-movflags",
                "+faststart",
                output_path,
            ]
            self._run_ffmpeg(
                command,
                expected_duration=total_duration,
                cancel_event=cancel_event,
                on_log=on_log,
                on_progress=on_progress,
                stage="Concat copy",
            )
        finally:
            if list_path:
                Path(list_path).unlink(missing_ok=True)
        _assert_output(output_path)
        return output_path

    def _merge_reencode(
        self,
        video_paths: list[str],
        output_path: str,
        *,
        infos: list[MediaInfo],
        options: MergeOptions,
        cancel_event: Event | None,
        on_log: Callable[[str], None] | None,
        on_progress: Callable[[RenderProgress], None] | None,
    ) -> str:
        command, expected_duration = self._build_reencode_command(video_paths, output_path, infos, options)
        self._run_ffmpeg(
            command,
            expected_duration=expected_duration,
            cancel_event=cancel_event,
            on_log=on_log,
            on_progress=on_progress,
            stage="Re-encode merge",
        )
        _assert_output(output_path)
        return output_path

    def _build_reencode_command(
        self, video_paths: list[str], output_path: str, infos: list[MediaInfo], options: MergeOptions
    ) -> tuple[list[str], float]:
        args = [self.ffmpeg_path, "-y", "-hide_banner"]
        for path in video_paths:
            args.extend(["-i", path])
        width, height, target_fps = _target_video_format(infos, options)
        filter_parts: list[str] = []
        video_labels: list[str] = []
        audio_labels: list[str] = []
        for index, info in enumerate(infos):
            video_label = f"[v{index}]"
            audio_label = f"[a{index}]"
            filter_parts.append(
                f"[{index}:v:0]{_video_chain(width, height, target_fps)},setpts=PTS-STARTPTS{video_label}"
            )
            if info.has_audio:
                filter_parts.append(
                    f"[{index}:a:0]aresample={options.audio_sample_rate},"
                    f"aformat=sample_fmts=fltp:sample_rates={options.audio_sample_rate}:channel_layouts=stereo,"
                    f"asetpts=PTS-STARTPTS{audio_label}"
                )
            else:
                duration = max(info.duration, 0.1)
                filter_parts.append(
                    f"anullsrc=channel_layout=stereo:sample_rate={options.audio_sample_rate},"
                    f"atrim=0:{duration:.3f},asetpts=PTS-STARTPTS{audio_label}"
                )
            video_labels.append(video_label)
            audio_labels.append(audio_label)
        transition = (options.transition or "none").lower()
        if transition == "fade":
            final_video, final_audio, expected_duration = _append_fade_graph(
                filter_parts, video_labels, audio_labels, infos, options.transition_duration
            )
        else:
            joined = "".join(f"{video}{audio}" for video, audio in zip(video_labels, audio_labels, strict=True))
            filter_parts.append(f"{joined}concat=n={len(infos)}:v=1:a=1[vout][aout]")
            final_video, final_audio = "[vout]", "[aout]"
            expected_duration = sum(max(info.duration, 0.0) for info in infos)
        args.extend(["-filter_complex", ";".join(filter_parts), "-map", final_video, "-map", final_audio])
        args.extend(["-c:v", options.encoder])
        if options.video_bitrate.strip():
            args.extend(["-b:v", options.video_bitrate.strip()])
        else:
            args.extend(video_encoder_quality_args(options.encoder, options.crf, options.ffmpeg_preset))
        if options.video_bitrate.strip():
            args.extend(["-preset", _encoder_preset(options.encoder, options.ffmpeg_preset)])
        args.extend(["-c:a", "aac", "-b:a", options.audio_bitrate or "192k", "-movflags", "+faststart", output_path])
        return args, expected_duration

    def _build_normalize_command(
        self,
        input_path: str,
        output_path: str,
        info: MediaInfo,
        options: MergeOptions,
        width: int,
        height: int,
        target_fps: float,
    ) -> list[str]:
        args = [self.ffmpeg_path, "-y", "-hide_banner", "-i", input_path]
        filter_parts = [f"[0:v:0]{_video_chain(width, height, target_fps)},setpts=PTS-STARTPTS[vout]"]
        if info.has_audio:
            filter_parts.append(
                f"[0:a:0]aresample={options.audio_sample_rate},"
                f"aformat=sample_fmts=fltp:sample_rates={options.audio_sample_rate}:channel_layouts=stereo,"
                f"asetpts=PTS-STARTPTS[aout]"
            )
        else:
            filter_parts.append(
                f"anullsrc=channel_layout=stereo:sample_rate={options.audio_sample_rate},"
                f"atrim=0:{max(info.duration, 0.1):.3f},asetpts=PTS-STARTPTS[aout]"
            )
        args.extend(["-filter_complex", ";".join(filter_parts), "-map", "[vout]", "-map", "[aout]"])
        args.extend(["-c:v", options.encoder])
        if options.video_bitrate.strip():
            args.extend(["-b:v", options.video_bitrate.strip()])
        else:
            args.extend(video_encoder_quality_args(options.encoder, options.crf, options.ffmpeg_preset))
        if options.video_bitrate.strip():
            args.extend(["-preset", _encoder_preset(options.encoder, options.ffmpeg_preset)])
        args.extend(["-c:a", "aac", "-b:a", options.audio_bitrate or "192k", "-movflags", "+faststart", output_path])
        return args

    def _run_ffmpeg(
        self,
        command: list[str],
        *,
        expected_duration: float,
        cancel_event: Event | None,
        on_log: Callable[[str], None] | None,
        on_progress: Callable[[RenderProgress], None] | None,
        stage: str,
    ) -> None:
        logger.info("Run merge command: %s", _compact_command(command))
        started = time.monotonic()
        stderr_lines: list[str] = []
        stdout_text = ""
        self._process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            **new_process_group_popen_kwargs(),
        )
        try:
            assert self._process.stderr is not None
            for line in self._process.stderr:
                if cancel_event and cancel_event.is_set():
                    terminate_process_tree(self._process)
                    cleanup_partial_file(command[-1])
                    raise RuntimeError("Đã hủy merge bằng nút Cancel.")
                clean = line.rstrip()
                stderr_lines.append(clean)
                if on_log and _should_emit_ffmpeg_line(clean):
                    on_log(clean)
                seconds = parse_ffmpeg_time_seconds(clean)
                if seconds is not None and on_progress:
                    elapsed = time.monotonic() - started
                    percent = 0
                    eta = None
                    if expected_duration > 0:
                        percent = max(0, min(99, int(seconds / expected_duration * 100)))
                        eta = (elapsed / max(percent, 1)) * (100 - percent) if percent > 0 else None
                    on_progress(RenderProgress(percent, elapsed, eta, seconds, f"{stage}: {percent}%"))
            if self._process.stdout is not None:
                stdout_text = self._process.stdout.read()
            return_code = self._process.wait()
        finally:
            self._process = None
        _write_merge_log(command, stdout_text, "\n".join(stderr_lines), return_code)
        if return_code != 0:
            raise RuntimeError(
                "\n".join(stderr_lines[-35:]) or f"FFmpeg merge lỗi mã {return_code}. Xem log: {MERGE_FFMPEG_LOG_PATH}"
            )
        if on_progress:
            elapsed = time.monotonic() - started
            on_progress(RenderProgress(100, elapsed, 0.0, expected_duration, f"{stage}: hoàn tất"))

    def _check_cancel(self, cancel_event: Event | None) -> None:
        if cancel_event and cancel_event.is_set():
            raise RuntimeError("Job merge bị hủy.")

    def _log(self, on_log: Callable[[str], None] | None, message: str) -> None:
        logger.info(message)
        if on_log:
            on_log(message)


def _append_fade_graph(
    filter_parts: list[str],
    video_labels: list[str],
    audio_labels: list[str],
    infos: list[MediaInfo],
    duration: float,
) -> tuple[str, str, float]:
    fade = max(0.1, min(float(duration or 0.5), 3.0))
    if any(info.duration <= fade + 0.15 for info in infos):
        raise RuntimeError("Fade transition cần mọi clip dài hơn thời lượng fade. Hãy giảm fade hoặc tắt transition.")
    current_video = video_labels[0]
    current_audio = audio_labels[0]
    offset = max(0.0, infos[0].duration - fade)
    for index in range(1, len(infos)):
        out_video = f"[vxf{index}]"
        out_audio = f"[axf{index}]"
        filter_parts.append(
            f"{current_video}{video_labels[index]}xfade=transition=fade:duration={fade:.3f}:offset={offset:.3f}{out_video}"
        )
        filter_parts.append(
            f"{current_audio}{audio_labels[index]}acrossfade=d={fade:.3f}:curve1=tri:curve2=tri{out_audio}"
        )
        current_video = out_video
        current_audio = out_audio
        offset += max(0.0, infos[index].duration - fade)
    expected_duration = sum(max(info.duration, 0.0) for info in infos) - fade * (len(infos) - 1)
    return current_video, current_audio, max(0.1, expected_duration)


def _target_video_format(infos: list[MediaInfo], options: MergeOptions) -> tuple[int, int, float]:
    first = infos[0]
    first_w = int(first.width or 1280)
    first_h = int(first.height or 720)
    ratio = (options.ratio or "source").lower()
    resolution = (options.resolution or "source").lower()
    if resolution == "720p":
        base_h = 720
    elif resolution == "1080p":
        base_h = 1080
    else:
        base_h = first_h
    if ratio in {"16:9", "youtube"}:
        width, height = _even(round(base_h * 16 / 9)), _even(base_h)
    elif ratio in {"9:16", "shorts", "tiktok"}:
        width, height = _even(base_h), _even(round(base_h * 16 / 9))
    elif ratio == "1:1":
        side = _even(base_h)
        width, height = side, side
    elif resolution in {"720p", "1080p"}:
        aspect = first_w / max(first_h, 1)
        width, height = _even(round(base_h * aspect)), _even(base_h)
    else:
        width, height = _even(first_w), _even(first_h)
    fps = float(options.fps or first.fps or 30.0)
    return max(width, 2), max(height, 2), max(fps, 1.0)


def _video_chain(width: int, height: int, fps: float) -> str:
    return (
        f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black,"
        f"setsar=1,fps={fps:.3f},format=yuv420p"
    )


def _copy_signature(info: MediaInfo) -> dict[str, object]:
    return {
        "video_codec": info.video_codec,
        "audio_codec": info.audio_codec if info.has_audio else "none",
        "audio_sample_rate": int(info.audio_sample_rate or 0) if info.has_audio else 0,
        "audio_channels": int(info.audio_channels or 0) if info.has_audio else 0,
        "width": int(info.width or 0),
        "height": int(info.height or 0),
        "fps": round(float(info.fps or 0.0), 3),
        "has_audio": bool(info.has_audio),
    }


def _mp4_copy_safe(info: MediaInfo) -> bool:
    video_ok = (info.video_codec or "").lower() in {"h264", "hevc", "mpeg4"}
    audio = (info.audio_codec or "").lower()
    audio_ok = not info.has_audio or audio in {"aac", "mp3", "mp4a", "ac3"}
    return video_ok and audio_ok


def _concat_escape(path: Path) -> str:
    return path.as_posix().replace("'", "'\\''")


def _encoder_preset(encoder: str, preset: str) -> str:
    value = (preset or "medium").lower()
    if "nvenc" in (encoder or "").lower():
        return {"ultrafast": "p1", "fast": "p3", "medium": "p4", "slow": "p7"}.get(value, "p4")
    return value if value in {"ultrafast", "fast", "medium", "slow", "veryfast", "slower"} else "medium"


def _even(value: int | float) -> int:
    result = int(round(float(value)))
    return result if result % 2 == 0 else result + 1


def _safe_name(value: str) -> str:
    safe = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in value).strip("_")
    return safe or "clip"


def _assert_output(output_path: str) -> None:
    target = Path(output_path)
    if not target.exists() or target.stat().st_size <= 0:
        raise RuntimeError(f"FFmpeg không tạo được output MP4: {output_path}")


def _should_emit_ffmpeg_line(line: str) -> bool:
    lowered = line.lower()
    return (
        "duration:" in lowered
        or "time=" in lowered
        or "error" in lowered
        or "invalid" in lowered
        or "frame=" in lowered
        or "speed=" in lowered
    )


def _write_merge_log(command: list[str], stdout: str, stderr: str, return_code: int) -> None:
    MERGE_FFMPEG_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with MERGE_FFMPEG_LOG_PATH.open("a", encoding="utf-8") as handle:
        handle.write("\n" + "=" * 88 + "\n")
        handle.write(f"Command: {subprocess.list2cmdline(command)}\n")
        handle.write(f"Return code: {return_code}\n")
        if stdout.strip():
            handle.write("\n[stdout]\n")
            handle.write(stdout.rstrip() + "\n")
        if stderr.strip():
            handle.write("\n[stderr]\n")
            handle.write(stderr.rstrip() + "\n")


def _compact_command(command: list[str]) -> str:
    text = subprocess.list2cmdline(command)
    if len(text) <= 1600:
        return text
    return text[:1400] + " ... " + text[-180:]


def _ffprobe_for_ffmpeg(ffmpeg_path: str) -> str:
    resolved = shutil.which(ffmpeg_path)
    path = Path(resolved or ffmpeg_path)
    if path.name.lower().startswith("ffmpeg") and (path.parent != Path(".") or resolved):
        suffix = path.suffix or ".exe"
        candidate = path.with_name(f"ffprobe{suffix}")
        if candidate.exists():
            return str(candidate)
    return "ffprobe"
