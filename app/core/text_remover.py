from __future__ import annotations

import json
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from threading import Event
from typing import Any

from app.core.models.errors import ValidationError
from app.core.ocr_text_detector import TextBBox
from app.core.old_subtitle_cleaner import SubtitleCleanOptions
from app.core.services.ffmpeg_service import FfmpegService

LogCallback = Callable[[str], None]
FAST_INPAINT_REGION_LIMIT = 8


@dataclass(slots=True)
class TextRemovalOptions:
    mode: str = "blur"
    padding: int = 12
    blur_strength: int = 18
    box_color: str = "black"
    box_opacity: float = 1.0
    crf: int = 23
    preset: str = "ultrafast"
    video_codec: str = "libx264"
    audio_codec: str = "copy"

    def normalized(self) -> TextRemovalOptions:
        mode = str(self.mode or "blur").strip().lower()
        if mode in {
            "blur_box",
            "softbox",
            "mask",
            "semi-transparent box",
            "semi_transparent_box",
            "semi-transparent-box",
            "subtitle_box",
            "text_background",
            "caption_box",
        }:
            mode = "box"
        if mode not in {"blur", "box", "inpaint", "delogo"}:
            mode = "blur"
        return TextRemovalOptions(
            mode=mode,
            padding=max(8, min(36, int(self.padding or 12))),
            blur_strength=max(1, min(60, int(self.blur_strength or 18))),
            box_color=_safe_ffmpeg_color(self.box_color or "black"),
            box_opacity=max(0.0, min(1.0, float(self.box_opacity if self.box_opacity is not None else 0.72))),
            crf=max(12, min(35, int(self.crf or 23))),
            preset=str(self.preset or "ultrafast").strip() or "ultrafast",
            video_codec=str(self.video_codec or "libx264").strip() or "libx264",
            audio_codec=str(self.audio_codec or "copy").strip() or "copy",
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self.normalized())


@dataclass(slots=True)
class TextRemovalRegion:
    start_time: float
    end_time: float
    bbox: TextBBox
    confidence: float = 0.0
    text: str = ""
    id: str = ""
    region: str = "body"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "start_time": round(float(self.start_time), 3),
            "end_time": round(float(self.end_time), 3),
            "bbox": self.bbox.to_dict(),
            "confidence": round(float(self.confidence), 3),
            "text": self.text,
            "region": self.region,
        }


@dataclass(slots=True)
class TextRemovalResult:
    input_video: str
    output_video: str
    timeline_json: str
    mode_requested: str
    mode_used: str
    skipped: bool
    region_count: int
    processed_seconds: float
    command: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class TimelineTextRemover:
    def __init__(self, *, ffmpeg_path: str = "ffmpeg", ffprobe_path: str = "ffprobe"):
        self.ffmpeg = FfmpegService(ffmpeg_path, ffprobe_path)

    def remove_from_timeline_json(
        self,
        input_video: str,
        timeline_json: str | Path,
        output_video: str,
        *,
        options: TextRemovalOptions | None = None,
        cancel_event: Event | None = None,
        on_log: LogCallback | None = None,
    ) -> TextRemovalResult:
        source = self.ffmpeg.validate_input_file(input_video, known_media_only=True, min_size_bytes=32)
        metadata = self.ffmpeg.probe_video(str(source), require_audio=False)
        width = int(metadata.width or 0)
        height = int(metadata.height or 0)
        if width <= 0 or height <= 0:
            raise ValidationError("Không đọc được resolution video để xóa/làm mờ chữ gốc.")
        timeline_path = Path(timeline_json)
        if not timeline_path.exists():
            raise FileNotFoundError(f"Không tìm thấy timeline bbox: {timeline_json}")
        regions = load_text_regions_from_timeline(timeline_path)
        return self.remove_regions(
            str(source),
            regions,
            output_video,
            timeline_json=str(timeline_path),
            canvas_width=width,
            canvas_height=height,
            options=options,
            cancel_event=cancel_event,
            on_log=on_log,
        )

    def remove_regions(
        self,
        input_video: str,
        regions: list[TextRemovalRegion],
        output_video: str,
        *,
        timeline_json: str = "",
        canvas_width: int = 0,
        canvas_height: int = 0,
        options: TextRemovalOptions | None = None,
        cancel_event: Event | None = None,
        on_log: LogCallback | None = None,
    ) -> TextRemovalResult:
        source = self.ffmpeg.validate_input_file(input_video, known_media_only=True, min_size_bytes=32)
        opts = (options or TextRemovalOptions()).normalized()
        output = Path(output_video)
        output.parent.mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        warnings: list[str] = []
        mode_used = opts.mode

        valid_regions = [
            _clamp_region(region, canvas_width=canvas_width, canvas_height=canvas_height, padding=opts.padding)
            for region in regions
            if region.end_time > region.start_time and region.bbox.w > 0 and region.bbox.h > 0
        ]
        valid_regions = [region for region in valid_regions if region.bbox.w > 0 and region.bbox.h > 0]
        before_safety_filter = len(valid_regions)
        valid_regions = [
            region
            for region in valid_regions
            if _is_safe_text_removal_region(region, canvas_width=canvas_width, canvas_height=canvas_height)
        ]
        if before_safety_filter != len(valid_regions):
            warnings.append(
                f"Bo qua {before_safety_filter - len(valid_regions)} bbox blur qua lon de tranh lam mo ca video."
            )
            self._log(on_log, warnings[-1])
        if not valid_regions:
            warnings.append("Không phát hiện bbox trong timeline, bỏ qua bước xóa/làm mờ chữ gốc.")
            self._log(on_log, warnings[-1])
            command = self._copy_command(str(source), str(output))
            self.ffmpeg.run_command(
                command, on_stderr=lambda line: self._log(on_log, f"FFmpeg: {line}"), cancel_event=cancel_event
            )
            elapsed = time.monotonic() - started
            return TextRemovalResult(
                input_video=str(source),
                output_video=str(output),
                timeline_json=str(timeline_json or ""),
                mode_requested=opts.mode,
                mode_used=mode_used,
                skipped=True,
                region_count=0,
                processed_seconds=round(elapsed, 3),
                command=command,
                warnings=warnings,
            )

        if mode_used == "inpaint":
            if len(valid_regions) > FAST_INPAINT_REGION_LIMIT:
                mode_used = "blur"
                warnings.append(
                    f"OpenCV inpaint bi bo qua vi co {len(valid_regions)} bbox; fallback sang FFmpeg blur nhanh de tranh render qua cham."
                )
                self._log(on_log, warnings[-1])
            else:
                try:
                    return self._remove_regions_with_cv_inpaint(
                        str(source),
                        valid_regions,
                        str(output),
                        timeline_json=str(timeline_json or ""),
                        options=opts,
                        cancel_event=cancel_event,
                        on_log=on_log,
                        started=started,
                    )
                except Exception as exc:
                    mode_used = "blur"
                    warnings.append(f"OpenCV inpaint khong chay duoc, fallback sang FFmpeg blur nhanh: {exc}")
                    self._log(on_log, warnings[-1])

        if mode_used == "blur":
            self._log(on_log, "Text remover: dung FFmpeg blur filter thay vi OpenCV frame-by-frame de tang toc.")
            if len(valid_regions) > 40:
                before_count = len(valid_regions)
                valid_regions = _compact_regions_for_fast_blur(
                    valid_regions,
                    canvas_width=canvas_width,
                    canvas_height=canvas_height,
                    max_regions=18,
                )
                compacted_count = len(valid_regions)
                valid_regions = [
                    region
                    for region in valid_regions
                    if _is_safe_text_removal_region(region, canvas_width=canvas_width, canvas_height=canvas_height)
                ]
                if compacted_count != len(valid_regions):
                    warnings.append(f"Bo qua {compacted_count - len(valid_regions)} cum blur qua lon sau khi gom bbox.")
                    self._log(on_log, warnings[-1])
                self._log(
                    on_log,
                    f"Text remover: gom {before_count} bbox thanh {len(valid_regions)} cum blur cung vi tri de tranh lenh FFmpeg qua dai.",
                )
                if not valid_regions:
                    warnings.append("Tat ca cum blur deu qua lon, bo qua blur de tranh lam mo ca video.")
                    self._log(on_log, warnings[-1])
                    command = self._copy_command(str(source), str(output))
                    self.ffmpeg.run_command(
                        command, on_stderr=lambda line: self._log(on_log, f"FFmpeg: {line}"), cancel_event=cancel_event
                    )
                    elapsed = time.monotonic() - started
                    return TextRemovalResult(
                        input_video=str(source),
                        output_video=str(output),
                        timeline_json=str(timeline_json or ""),
                        mode_requested=opts.mode,
                        mode_used=mode_used,
                        skipped=True,
                        region_count=0,
                        processed_seconds=round(elapsed, 3),
                        command=command,
                        warnings=warnings,
                    )
        command = self.build_command(
            str(source),
            str(output),
            regions=valid_regions,
            mode=mode_used,
            options=opts,
            canvas_width=canvas_width,
            canvas_height=canvas_height,
        )
        self._log(
            on_log,
            f"Text remover: xử lý {len(valid_regions)} đoạn bbox, mode={mode_used}, padding={opts.padding}, blur={opts.blur_strength}.",
        )
        duration = self.ffmpeg.probe_duration(str(source)) or 0.0
        self._run_ffmpeg_with_progress(command, duration=duration, on_log=on_log, cancel_event=cancel_event)
        elapsed = time.monotonic() - started
        self._log(on_log, f"Text remover: hoàn tất {len(valid_regions)} đoạn trong {elapsed:.2f}s -> {output}")
        return TextRemovalResult(
            input_video=str(source),
            output_video=str(output),
            timeline_json=str(timeline_json or ""),
            mode_requested=opts.mode,
            mode_used=mode_used,
            skipped=False,
            region_count=len(valid_regions),
            processed_seconds=round(elapsed, 3),
            command=command,
            warnings=warnings,
        )

    def _remove_regions_with_cv_inpaint(
        self,
        input_video: str,
        regions: list[TextRemovalRegion],
        output_video: str,
        *,
        timeline_json: str,
        options: TextRemovalOptions,
        cancel_event: Event | None,
        on_log: LogCallback | None,
        started: float,
    ) -> TextRemovalResult:
        try:
            import cv2
        except Exception as exc:  # pragma: no cover - depends on optional local package
            raise RuntimeError(f"thieu OpenCV/cv2: {exc}") from exc

        output = Path(output_video)
        output.parent.mkdir(parents=True, exist_ok=True)
        cap = cv2.VideoCapture(input_video)
        if not cap.isOpened():
            raise RuntimeError("OpenCV khong mo duoc video dau vao.")
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        frame_width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        frame_height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if fps <= 0 or frame_width <= 0 or frame_height <= 0:
            cap.release()
            raise RuntimeError("OpenCV khong doc duoc FPS/resolution video.")

        self._log(
            on_log,
            f"Text remover: inpaint OpenCV {len(regions)} doan bbox, fps={fps:.2f}, frames={frame_count}.",
        )
        command = [
            self.ffmpeg.ffmpeg_path,
            "-y",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-s",
            f"{frame_width}x{frame_height}",
            "-r",
            f"{fps:.6f}",
            "-i",
            "pipe:0",
            "-i",
            input_video,
            "-map",
            "0:v:0",
            "-map",
            "1:a?",
            "-c:v",
            options.video_codec,
            "-preset",
            options.preset,
            "-crf",
            str(options.crf),
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            options.audio_codec,
            "-movflags",
            "+faststart",
            output_video,
        ]
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        frame_regions = _regions_by_frame(regions, fps=fps, frame_count=frame_count)
        frame_index = 0
        stderr = b""
        try:
            while True:
                if cancel_event and cancel_event.is_set():
                    process.kill()
                    raise RuntimeError("Da huy xu ly chu goc.")
                ok, frame = cap.read()
                if not ok:
                    break
                for region in frame_regions.get(frame_index, ()):
                    _apply_frame_inpaint(frame, region.bbox)
                if process.stdin is None:
                    raise RuntimeError("FFmpeg pipe khong san sang de ghi frame.")
                process.stdin.write(frame.tobytes())
                frame_index += 1
                if frame_index and frame_index % 250 == 0:
                    self._log(on_log, f"Text remover: da inpaint {frame_index}/{frame_count or '?'} frame.")
        except BrokenPipeError as exc:
            process.kill()
            stderr = process.stderr.read() if process.stderr is not None else b""
            raise RuntimeError(
                stderr.decode("utf-8", errors="replace").strip() or "FFmpeg pipe dong som khi ghi frame."
            ) from exc
        finally:
            cap.release()
            if process.stdin is not None:
                with _suppress_broken_pipe():
                    process.stdin.close()
        if process.stdout is not None:
            process.stdout.close()
        if process.stderr is not None:
            stderr += process.stderr.read() or b""
        return_code = process.wait()
        if return_code != 0:
            message = stderr.decode("utf-8", errors="replace").strip() or f"FFmpeg encode inpaint tra ma {return_code}."
            raise RuntimeError(message)

        elapsed = time.monotonic() - started
        self._log(on_log, f"Text remover: hoan tat inpaint OpenCV {len(regions)} doan trong {elapsed:.2f}s -> {output}")
        return TextRemovalResult(
            input_video=input_video,
            output_video=str(output),
            timeline_json=timeline_json,
            mode_requested=options.mode,
            mode_used="inpaint",
            skipped=False,
            region_count=len(regions),
            processed_seconds=round(elapsed, 3),
            command=command,
            warnings=[],
        )

    def _remove_regions_with_cv_blur(
        self,
        input_video: str,
        regions: list[TextRemovalRegion],
        output_video: str,
        *,
        timeline_json: str,
        options: TextRemovalOptions,
        cancel_event: Event | None,
        on_log: LogCallback | None,
        started: float,
    ) -> TextRemovalResult:
        try:
            import cv2
        except Exception as exc:  # pragma: no cover - depends on optional local package
            raise RuntimeError(f"thiếu OpenCV/cv2: {exc}") from exc

        output = Path(output_video)
        output.parent.mkdir(parents=True, exist_ok=True)
        cap = cv2.VideoCapture(input_video)
        if not cap.isOpened():
            raise RuntimeError("OpenCV không mở được video đầu vào.")
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        frame_width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        frame_height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if fps <= 0 or frame_width <= 0 or frame_height <= 0:
            cap.release()
            raise RuntimeError("OpenCV không đọc được FPS/resolution video.")

        kernel = _odd_kernel_size(options.blur_strength)
        self._log(
            on_log,
            f"Text remover: blur OpenCV {len(regions)} đoạn bbox, fps={fps:.2f}, "
            f"frames={frame_count}, kernel={kernel}.",
        )
        try:
            return self._remove_regions_with_cv_blur_pipe(
                input_video,
                regions,
                output_video,
                timeline_json=timeline_json,
                options=options,
                cancel_event=cancel_event,
                on_log=on_log,
                started=started,
                cap=cap,
                fps=fps,
                frame_width=frame_width,
                frame_height=frame_height,
                frame_count=frame_count,
                kernel=kernel,
            )
        except Exception as exc:
            self._log(on_log, f"Text remover: pipe FFmpeg loi, fallback sang writer tam: {exc}")
            cap.release()
            cap = cv2.VideoCapture(input_video)
            if not cap.isOpened():
                raise RuntimeError("OpenCV khong mo lai duoc video dau vao sau fallback.") from exc
        command: list[str] = []
        with tempfile.TemporaryDirectory(prefix="text_blur_cv_") as tmp_dir:
            temp_video = str(Path(tmp_dir) / "video_blurred_no_audio.mp4")
            writer = cv2.VideoWriter(temp_video, cv2.VideoWriter_fourcc(*"mp4v"), fps, (frame_width, frame_height))
            if not writer.isOpened():
                cap.release()
                raise RuntimeError("OpenCV không tạo được video writer.")

            frame_index = 0
            try:
                while True:
                    if cancel_event and cancel_event.is_set():
                        raise RuntimeError("Đã hủy xử lý chữ gốc.")
                    ok, frame = cap.read()
                    if not ok:
                        break
                    timestamp = frame_index / fps
                    active = [item for item in regions if item.start_time <= timestamp <= item.end_time]
                    for region in active:
                        _apply_frame_blur(frame, region.bbox, kernel=kernel)
                    writer.write(frame)
                    frame_index += 1
                    if frame_index and frame_index % 250 == 0:
                        self._log(on_log, f"Text remover: đã blur {frame_index}/{frame_count or '?'} frame.")
            finally:
                cap.release()
                writer.release()

            command = [
                self.ffmpeg.ffmpeg_path,
                "-y",
                "-hide_banner",
                "-i",
                temp_video,
                "-i",
                input_video,
                "-map",
                "0:v:0",
                "-map",
                "1:a?",
                "-c:v",
                options.video_codec,
                "-preset",
                options.preset,
                "-crf",
                str(options.crf),
                "-c:a",
                options.audio_codec,
                "-movflags",
                "+faststart",
                output_video,
            ]
            self.ffmpeg.run_command(
                command, on_stderr=lambda line: self._log(on_log, f"FFmpeg: {line}"), cancel_event=cancel_event
            )

        elapsed = time.monotonic() - started
        self._log(on_log, f"Text remover: hoàn tất blur OpenCV {len(regions)} đoạn trong {elapsed:.2f}s -> {output}")
        return TextRemovalResult(
            input_video=input_video,
            output_video=str(output),
            timeline_json=timeline_json,
            mode_requested=options.mode,
            mode_used="blur",
            skipped=False,
            region_count=len(regions),
            processed_seconds=round(elapsed, 3),
            command=command,
            warnings=[],
        )

    def _remove_regions_with_cv_blur_pipe(
        self,
        input_video: str,
        regions: list[TextRemovalRegion],
        output_video: str,
        *,
        timeline_json: str,
        options: TextRemovalOptions,
        cancel_event: Event | None,
        on_log: LogCallback | None,
        started: float,
        cap: Any,
        fps: float,
        frame_width: int,
        frame_height: int,
        frame_count: int,
        kernel: int,
    ) -> TextRemovalResult:
        output = Path(output_video)
        command = [
            self.ffmpeg.ffmpeg_path,
            "-y",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-s",
            f"{frame_width}x{frame_height}",
            "-r",
            f"{fps:.6f}",
            "-i",
            "pipe:0",
            "-i",
            input_video,
            "-map",
            "0:v:0",
            "-map",
            "1:a?",
            "-c:v",
            options.video_codec,
            "-preset",
            options.preset,
            "-crf",
            str(options.crf),
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            options.audio_codec,
            "-movflags",
            "+faststart",
            output_video,
        ]
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        frame_regions = _regions_by_frame(regions, fps=fps, frame_count=frame_count)
        frame_index = 0
        stderr = b""
        try:
            while True:
                if cancel_event and cancel_event.is_set():
                    process.kill()
                    raise RuntimeError("Da huy xu ly chu goc.")
                ok, frame = cap.read()
                if not ok:
                    break
                for region in frame_regions.get(frame_index, ()):
                    _apply_frame_blur(frame, region.bbox, kernel=kernel)
                if process.stdin is None:
                    raise RuntimeError("FFmpeg pipe khong san sang de ghi frame.")
                process.stdin.write(frame.tobytes())
                frame_index += 1
                if frame_index and frame_index % 250 == 0:
                    self._log(on_log, f"Text remover: da blur {frame_index}/{frame_count or '?'} frame.")
        except BrokenPipeError as exc:
            process.kill()
            stderr = process.stderr.read() if process.stderr is not None else b""
            raise RuntimeError(
                stderr.decode("utf-8", errors="replace").strip() or "FFmpeg pipe dong som khi ghi frame."
            ) from exc
        finally:
            cap.release()
            if process.stdin is not None:
                with _suppress_broken_pipe():
                    process.stdin.close()
        if process.stdout is not None:
            process.stdout.close()
        if process.stderr is not None:
            stderr += process.stderr.read() or b""
        return_code = process.wait()
        if return_code != 0:
            message = stderr.decode("utf-8", errors="replace").strip() or f"FFmpeg encode blur tra ma {return_code}."
            raise RuntimeError(message)

        elapsed = time.monotonic() - started
        self._log(
            on_log, f"Text remover: hoan tat blur OpenCV pipe {len(regions)} doan trong {elapsed:.2f}s -> {output}"
        )
        return TextRemovalResult(
            input_video=input_video,
            output_video=str(output),
            timeline_json=timeline_json,
            mode_requested=options.mode,
            mode_used="blur",
            skipped=False,
            region_count=len(regions),
            processed_seconds=round(elapsed, 3),
            command=command,
            warnings=[],
        )

    def build_command(
        self,
        input_video: str,
        output_video: str,
        *,
        regions: list[TextRemovalRegion],
        mode: str,
        options: TextRemovalOptions,
        canvas_width: int = 0,
        canvas_height: int = 0,
    ) -> list[str]:
        filter_parts: list[str] = []
        video_label = "[0:v:0]"
        for index, region in enumerate(regions, start=1):
            if mode == "box":
                next_label = f"[tr{index}]"
                enable = _enable_expr(region.start_time, region.end_time)
                filter_parts.append(
                    f"{video_label}drawbox=x={region.bbox.x}:y={region.bbox.y}:w={region.bbox.w}:h={region.bbox.h}:"
                    f"color={options.box_color}@{options.box_opacity:.3f}:t=fill:enable='{enable}'{next_label}"
                )
                video_label = next_label
                continue
            if mode == "delogo":
                next_label = f"[tr{index}]"
                enable = _enable_expr(region.start_time, region.end_time)
                x, y, w, h = _delogo_safe_bbox(region.bbox, canvas_width=canvas_width, canvas_height=canvas_height)
                filter_parts.append(f"{video_label}delogo=x={x}:y={y}:w={w}:h={h}:show=0:enable='{enable}'{next_label}")
                video_label = next_label
                continue
            video_label = _append_timed_blur_filter(
                filter_parts,
                video_label,
                region,
                index=index,
                blur_strength=options.blur_strength,
            )
        filter_parts.append(f"{video_label}format=yuv420p[vout]")
        command = [
            self.ffmpeg.ffmpeg_path,
            "-y",
            "-hide_banner",
            "-nostats",
            "-progress",
            "pipe:2",
            "-i",
            input_video,
            "-filter_complex",
            ";".join(filter_parts),
            "-map",
            "[vout]",
            "-map",
            "0:a?",
            "-c:v",
            options.video_codec,
            "-preset",
            options.preset,
            "-crf",
            str(options.crf),
            "-c:a",
            options.audio_codec,
            "-movflags",
            "+faststart",
            output_video,
        ]
        return command

    def _run_ffmpeg_with_progress(
        self,
        command: list[str],
        *,
        duration: float,
        on_log: LogCallback | None,
        cancel_event: Event | None,
    ) -> None:
        last_percent = -1
        last_logged_at = 0.0

        def _on_stderr(line: str) -> None:
            nonlocal last_percent, last_logged_at
            seconds = _parse_ffmpeg_progress_seconds(line)
            if seconds is not None and duration > 0:
                percent = max(1, min(99, int(seconds / max(duration, 0.001) * 100)))
                now = time.monotonic()
                if percent >= last_percent + 5 or now - last_logged_at >= 8.0:
                    last_percent = percent
                    last_logged_at = now
                    self._log(on_log, f"Text remover: FFmpeg mask {percent}% ({seconds:.1f}/{duration:.1f}s).")
                return
            if _is_ffmpeg_status_line(line):
                self._log(on_log, f"FFmpeg: {line}")

        self.ffmpeg.run_command(command, on_stderr=_on_stderr, cancel_event=cancel_event)

    def _copy_command(self, input_video: str, output_video: str) -> list[str]:
        return [
            self.ffmpeg.ffmpeg_path,
            "-y",
            "-hide_banner",
            "-i",
            input_video,
            "-map",
            "0",
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            output_video,
        ]

    def _log(self, on_log: LogCallback | None, message: str) -> None:
        if on_log:
            on_log(message)


def load_text_regions_from_timeline(path: str | Path) -> list[TextRemovalRegion]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    entries = data.get("timeline") or data.get("regions") or []
    regions: list[TextRemovalRegion] = []
    for index, item in enumerate(entries, start=1):
        if not isinstance(item, dict):
            continue
        region = _region_from_dict(item, index=index)
        if region is not None:
            regions.append(region)
    return regions


def text_regions_to_clean_options(
    timeline_json: str | Path,
    *,
    canvas_width: int = 0,
    canvas_height: int = 0,
    padding: int = 12,
    blur_strength: int = 18,
    mode: str = "blur",
    box_opacity: float = 0.94,
    max_regions: int = 0,
) -> list[SubtitleCleanOptions]:
    return text_removal_regions_to_clean_options(
        load_text_regions_from_timeline(timeline_json),
        canvas_width=canvas_width,
        canvas_height=canvas_height,
        padding=padding,
        blur_strength=blur_strength,
        mode=mode,
        box_opacity=box_opacity,
        max_regions=max_regions,
    )


def text_removal_regions_to_clean_options(
    source_regions: list[TextRemovalRegion],
    *,
    canvas_width: int = 0,
    canvas_height: int = 0,
    padding: int = 12,
    blur_strength: int = 18,
    mode: str = "blur",
    box_opacity: float = 0.94,
    max_regions: int = 0,
) -> list[SubtitleCleanOptions]:
    mode_name = str(mode or "").strip().lower()
    force_box = mode_name in {"box", "blur_box", "softbox", "mask"}
    subtitle_box_mode = mode_name in {"subtitle_box", "text_background", "caption_box"}
    if not force_box and not subtitle_box_mode:
        source_regions = _merge_fragmented_visual_subtitle_regions(
            source_regions,
            canvas_width=canvas_width,
            canvas_height=canvas_height,
            padding=padding,
        )
    regions = [
        _clamp_region(region, canvas_width=canvas_width, canvas_height=canvas_height, padding=padding)
        for region in source_regions
        if region.end_time > region.start_time and region.bbox.w > 0 and region.bbox.h > 0
    ]
    regions = [
        region
        for region in regions
        if region.bbox.w > 0
        and region.bbox.h > 0
        and _is_safe_text_removal_region(region, canvas_width=canvas_width, canvas_height=canvas_height)
    ]
    if max_regions and len(regions) > int(max_regions):
        regions = _compact_regions_for_fast_blur(
            regions,
            canvas_width=canvas_width,
            canvas_height=canvas_height,
            max_regions=max(1, int(max_regions)),
        )
        regions = [
            region
            for region in regions
            if _is_safe_text_removal_region(region, canvas_width=canvas_width, canvas_height=canvas_height)
        ]

    opacity = float(box_opacity if box_opacity is not None else 0.94)
    if opacity <= 1.0:
        opacity *= 100.0
    clean_regions: list[SubtitleCleanOptions] = []
    for region in regions:
        region_name = str(region.region or "").strip().lower()
        region_text = str(region.text or "").strip()
        use_box = force_box or (subtitle_box_mode and region_name in {"subtitle", "bottom"} and not region_text)
        clean_regions.append(
            SubtitleCleanOptions(
                x=region.bbox.x,
                y=region.bbox.y,
                width=region.bbox.w,
                height=region.bbox.h,
                blur_enabled=not use_box,
                blur_strength=max(1, min(32, int(blur_strength or 18))),
                box_enabled=use_box,
                box_opacity=max(0, min(100, int(round(opacity)))),
                start_time=max(0.0, float(region.start_time)),
                end_time=max(0.0, float(region.end_time)),
            ).clamped(canvas_width, canvas_height)
        )
    if subtitle_box_mode:
        clean_regions = _merge_adjacent_subtitle_box_regions(clean_regions)
    return clean_regions


def _merge_fragmented_visual_subtitle_regions(
    source_regions: list[TextRemovalRegion],
    *,
    canvas_width: int,
    canvas_height: int,
    padding: int,
) -> list[TextRemovalRegion]:
    width = max(0, int(canvas_width or 0))
    height = max(0, int(canvas_height or 0))
    if len(source_regions) < 2 or width <= 0 or height <= 0:
        return source_regions

    groups: list[dict[str, Any]] = []
    passthrough: list[tuple[int, TextRemovalRegion]] = []
    for index, region in enumerate(source_regions):
        if not _is_visual_subtitle_fragment_region(region, canvas_width=width, canvas_height=height):
            passthrough.append((index, region))
            continue
        for group in groups:
            if _visual_subtitle_fragment_fits_group(
                group,
                region,
                canvas_width=width,
                canvas_height=height,
            ):
                _add_visual_subtitle_fragment_to_group(group, region)
                break
        else:
            groups.append(
                {
                    "order": index,
                    "items": [region],
                    "bbox": TextBBox(x=region.bbox.x, y=region.bbox.y, w=region.bbox.w, h=region.bbox.h),
                    "start_time": float(region.start_time),
                    "end_time": float(region.end_time),
                    "confidence": float(region.confidence or 0.0),
                }
            )

    if not groups:
        return source_regions
    merged: list[tuple[int, TextRemovalRegion]] = passthrough
    for group in groups:
        items = group["items"]
        if len(items) == 1:
            merged.append((int(group["order"]), items[0]))
            continue
        first = items[0]
        bbox = _expand_merged_visual_subtitle_bbox(
            group["bbox"],
            canvas_width=width,
            canvas_height=height,
        )
        region_name = (
            "subtitle"
            if any(str(item.region or "").strip().lower() == "subtitle" for item in items)
            else "bottom"
        )
        merged_region = TextRemovalRegion(
            id=f"{first.id or 'subtitle'}_merged_{len(items)}",
            start_time=float(group["start_time"]),
            end_time=float(group["end_time"]),
            bbox=bbox,
            confidence=float(group["confidence"]),
            text="",
            region=region_name,
        )
        if not _merged_visual_subtitle_region_is_safe(
            merged_region,
            canvas_width=width,
            canvas_height=height,
            padding=padding,
        ):
            merged.extend((int(group["order"]), item) for item in items)
            continue
        merged.append(
            (
                int(group["order"]),
                merged_region,
            )
        )
    merged.sort(key=lambda item: item[0])
    return [region for _, region in merged]

def _is_visual_subtitle_fragment_region(
    region: TextRemovalRegion,
    *,
    canvas_width: int,
    canvas_height: int,
) -> bool:
    region_name = str(region.region or "").strip().lower()
    if region_name not in {"subtitle", "bottom"} or str(region.text or "").strip():
        return False
    if region.end_time <= region.start_time or region.bbox.w <= 0 or region.bbox.h <= 0:
        return False
    width = max(1, int(canvas_width or 0))
    height = max(1, int(canvas_height or 0))
    width_ratio = float(region.bbox.w) / float(width)
    height_ratio = float(region.bbox.h) / float(height)
    area_ratio = width_ratio * height_ratio
    center_y_ratio = (float(region.bbox.y) + float(region.bbox.h) / 2.0) / float(height)
    return (
        width_ratio <= 0.92
        and height_ratio <= 0.18
        and area_ratio <= 0.10
        and 0.30 <= center_y_ratio <= 0.94
    )

def _visual_subtitle_fragment_fits_group(
    group: dict[str, Any],
    region: TextRemovalRegion,
    *,
    canvas_width: int,
    canvas_height: int,
) -> bool:
    group_bbox = group["bbox"]
    if not _visual_subtitle_times_compatible(
        float(group["start_time"]),
        float(group["end_time"]),
        float(region.start_time),
        float(region.end_time),
    ):
        return False
    if not _visual_subtitle_bands_touch(group_bbox, region.bbox):
        return False
    candidate = _union_text_bbox(group_bbox, region.bbox)
    return _visual_subtitle_union_is_reasonable(
        candidate,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
    )

def _visual_subtitle_times_compatible(
    start_a: float,
    end_a: float,
    start_b: float,
    end_b: float,
) -> bool:
    if abs(start_a - start_b) <= 0.35 and abs(end_a - end_b) <= 0.65:
        return True
    overlap = max(0.0, min(end_a, end_b) - max(start_a, start_b))
    shortest = max(0.001, min(max(0.0, end_a - start_a), max(0.0, end_b - start_b)))
    return overlap / shortest >= 0.65

def _visual_subtitle_bands_touch(left: TextBBox, right: TextBBox) -> bool:
    left_top = int(left.y)
    left_bottom = int(left.y + left.h)
    right_top = int(right.y)
    right_bottom = int(right.y + right.h)
    min_height = max(1, min(int(left.h or 0), int(right.h or 0)))
    left_center = float(left_top + left_bottom) / 2.0
    right_center = float(right_top + right_bottom) / 2.0
    center_gap = abs(left_center - right_center)
    if center_gap <= max(12.0, min(40.0, float(min_height) * 0.55)):
        return True
    vertical_gap = max(0, max(left_top, right_top) - min(left_bottom, right_bottom))
    return vertical_gap <= max(8, min(24, int(round(min_height * 0.25)))) and center_gap <= max(
        24.0, float(min_height) * 0.75
    )

def _visual_subtitle_union_is_reasonable(
    bbox: TextBBox,
    *,
    canvas_width: int,
    canvas_height: int,
) -> bool:
    width = max(1, int(canvas_width or 0))
    height = max(1, int(canvas_height or 0))
    width_ratio = float(bbox.w) / float(width)
    height_ratio = float(bbox.h) / float(height)
    area_ratio = width_ratio * height_ratio
    center_y_ratio = (float(bbox.y) + float(bbox.h) / 2.0) / float(height)
    if not 0.28 <= center_y_ratio <= 0.95:
        return False
    if height_ratio > 0.19 or area_ratio > 0.13:
        return False
    return not (width_ratio > 0.96 and height_ratio > 0.12)

def _add_visual_subtitle_fragment_to_group(
    group: dict[str, Any], region: TextRemovalRegion
) -> None:
    group["items"].append(region)
    group["bbox"] = _union_text_bbox(group["bbox"], region.bbox)
    group["start_time"] = min(float(group["start_time"]), float(region.start_time))
    group["end_time"] = max(float(group["end_time"]), float(region.end_time))
    group["confidence"] = max(float(group["confidence"]), float(region.confidence or 0.0))

def _union_text_bbox(left: TextBBox, right: TextBBox) -> TextBBox:
    x1 = min(int(left.x), int(right.x))
    y1 = min(int(left.y), int(right.y))
    x2 = max(int(left.x + left.w), int(right.x + right.w))
    y2 = max(int(left.y + left.h), int(right.y + right.h))
    return TextBBox(x=x1, y=y1, w=max(1, x2 - x1), h=max(1, y2 - y1))

def _expand_merged_visual_subtitle_bbox(
    bbox: TextBBox,
    *,
    canvas_width: int,
    canvas_height: int,
) -> TextBBox:
    width = max(1, int(canvas_width or 0))
    height = max(1, int(canvas_height or 0))
    extra_x = max(4, min(24, int(round(float(bbox.h) * 0.18))))
    extra_y = max(0, min(8, int(round(float(bbox.h) * 0.06))))
    x1 = max(0, int(bbox.x) - extra_x)
    y1 = max(0, int(bbox.y) - extra_y)
    x2 = min(width, int(bbox.x + bbox.w) + extra_x)
    y2 = min(height, int(bbox.y + bbox.h) + extra_y)
    return TextBBox(x=x1, y=y1, w=max(1, x2 - x1), h=max(1, y2 - y1))

def _merged_visual_subtitle_region_is_safe(
    region: TextRemovalRegion,
    *,
    canvas_width: int,
    canvas_height: int,
    padding: int,
) -> bool:
    clamped = _clamp_region(
        region,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
        padding=padding,
    )
    return _is_safe_text_removal_region(
        clamped,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
    )

def _merge_adjacent_subtitle_box_regions(regions: list[SubtitleCleanOptions]) -> list[SubtitleCleanOptions]:
    if len(regions) < 2:
        return regions
    merged: list[SubtitleCleanOptions] = []
    current = regions[0]
    for candidate in regions[1:]:
        temporal_gap = float(candidate.start_time) - float(current.end_time)
        same_kind = (
            current.box_enabled
            and candidate.box_enabled
            and not current.blur_enabled
            and not candidate.blur_enabled
            and not current.crop_enabled
            and not candidate.crop_enabled
        )
        aligned = (
            abs(int(current.x) - int(candidate.x)) <= 6
            and abs(int(current.y) - int(candidate.y)) <= 6
            and abs(int(current.width) - int(candidate.width)) <= 10
            and abs(int(current.height) - int(candidate.height)) <= 10
        )
        if same_kind and aligned and temporal_gap <= 1.0:
            current = SubtitleCleanOptions(
                x=min(current.x, candidate.x),
                y=min(current.y, candidate.y),
                width=max(current.x + current.width, candidate.x + candidate.width) - min(current.x, candidate.x),
                height=max(current.y + current.height, candidate.y + candidate.height) - min(current.y, candidate.y),
                blur_enabled=False,
                blur_strength=max(int(current.blur_strength or 1), int(candidate.blur_strength or 1)),
                box_enabled=True,
                box_color=current.box_color,
                box_opacity=max(int(current.box_opacity or 0), int(candidate.box_opacity or 0)),
                crop_enabled=False,
                start_time=min(float(current.start_time), float(candidate.start_time)),
                end_time=max(float(current.end_time), float(candidate.end_time)),
            )
            continue
        merged.append(current)
        current = candidate
    merged.append(current)
    return merged


def _region_from_dict(item: dict[str, Any], *, index: int) -> TextRemovalRegion | None:
    region_name = str(item.get("region") or "body")
    bbox_data = _preferred_region_bbox_data(item, region_name=region_name)
    try:
        bbox = TextBBox(
            x=int(float(bbox_data.get("x") or 0)),
            y=int(float(bbox_data.get("y") or 0)),
            w=int(float(bbox_data.get("w") or bbox_data.get("width") or 0)),
            h=int(float(bbox_data.get("h") or bbox_data.get("height") or 0)),
        )
        return TextRemovalRegion(
            id=str(item.get("id") or f"region_{index:04d}"),
            start_time=float(
                item.get("start_time") if item.get("start_time") is not None else item.get("timestamp") or 0.0
            ),
            end_time=float(item.get("end_time") if item.get("end_time") is not None else item.get("timestamp") or 0.0),
            bbox=bbox,
            confidence=float(item.get("confidence") or 0.0),
            text=str(item.get("text") or ""),
            region=region_name,
        )
    except (TypeError, ValueError):
        return None


def _preferred_region_bbox_data(item: dict[str, Any], *, region_name: str) -> dict[str, Any]:
    bbox_data = item.get("bbox") or {}
    if not isinstance(bbox_data, dict):
        bbox_data = {}
    union_data = item.get("bbox_union") or {}
    if not isinstance(union_data, dict):
        return bbox_data
    if str(region_name or "").strip().lower() not in {"subtitle", "bottom"}:
        return bbox_data
    bbox_area = _bbox_data_area(bbox_data)
    union_area = _bbox_data_area(union_data)
    if union_area <= 0:
        return bbox_data
    if bbox_area <= 0:
        return union_data
    if union_area >= bbox_area and union_area <= max(bbox_area * 6, bbox_area + 50_000):
        return union_data
    return bbox_data


def _bbox_data_area(data: dict[str, Any]) -> int:
    try:
        width = int(float(data.get("w") or data.get("width") or 0))
        height = int(float(data.get("h") or data.get("height") or 0))
    except (TypeError, ValueError):
        return 0
    return max(0, width) * max(0, height)


def _clamp_region(
    region: TextRemovalRegion, *, canvas_width: int, canvas_height: int, padding: int
) -> TextRemovalRegion:
    pad = max(8, min(36, int(padding or 12)))
    subtitle_like = _looks_like_subtitle_band_region(
        region,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
    ) or _looks_like_raw_subtitle_stack_region(
        region,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
    )
    visual_subtitle_like = subtitle_like and not str(region.text or "").strip()
    pad_x = pad
    pad_top = pad
    pad_bottom = pad
    if subtitle_like:
        pad_x = max(12, min(36, int(round(pad * 1.25))))
        pad_top = max(10, min(30, int(round(pad * 1.15))))
        pad_bottom = max(pad_top + 4, min(36, int(round(pad * 1.50))))
    center_y_ratio = (
        (float(region.bbox.y) + float(region.bbox.h) / 2.0) / float(canvas_height) if canvas_height > 0 else 0.0
    )
    # Chỉ giữ lane mỏng quanh mặt khi caller yêu cầu padding nhỏ (chế độ bảo vệ
    # khuôn mặt, ví dụ final render dùng padding 8-10). Khi caller yêu cầu padding
    # rộng (>12) thì mở rộng lane theo chiều dọc để che hết viền chữ phụ đề gốc.
    face_protection_padding = pad <= 12
    face_level_visual_subtitle = (
        visual_subtitle_like
        and face_protection_padding
        and canvas_height > canvas_width
        and 0.42 <= center_y_ratio <= 0.58
    )
    if face_level_visual_subtitle:
        pad_x = max(4, min(8, int(round(pad * 0.50))))
        pad_top = max(3, min(6, int(round(pad * 0.40))))
        pad_bottom = max(4, min(8, int(round(pad * 0.55))))
    x1 = int(region.bbox.x) - pad_x
    y1 = int(region.bbox.y) - pad_top
    x2 = int(region.bbox.x) + int(region.bbox.w) + pad_x
    y2 = int(region.bbox.y) + int(region.bbox.h) + pad_bottom
    if visual_subtitle_like and not face_level_visual_subtitle:
        # Phụ đề gốc thường có viền/đổ bóng cao hơn bbox text thuần. Khi caller yêu
        # cầu padding rộng, nới chiều cao lane lên tối thiểu ~1.5x bbox (và ít nhất
        # một mức sàn) để blur che hết viền chữ, tránh lộ outline ở mép trên/dưới.
        min_lane_height = max(
            int(round(float(region.bbox.h) * 1.55)),
            int(region.bbox.h) + pad_top + pad_bottom + 24,
        )
        current_height = y2 - y1
        if current_height < min_lane_height:
            extra = min_lane_height - current_height
            extra_top = extra // 2
            extra_bottom = extra - extra_top
            y1 -= extra_top
            y2 += extra_bottom
    if visual_subtitle_like and canvas_width > 0 and not face_level_visual_subtitle:
        width_ratio = float(region.bbox.w) / float(max(1, canvas_width))
        if width_ratio < 0.30:
            center_x = float(region.bbox.x) + float(region.bbox.w) / 2.0
            extra_side = max(36, int(round(float(region.bbox.h) * 0.55)))
            desired_width = max(
                int(x2 - x1),
                int(round(float(region.bbox.w) + extra_side * 2)),
            )
            max_width_ratio = 0.48 if canvas_height > canvas_width else 0.42
            desired_width = min(int(round(canvas_width * max_width_ratio)), canvas_width, desired_width)
            x1 = int(round(center_x - desired_width / 2.0))
            x2 = x1 + desired_width
        elif width_ratio < 0.55:
            center_x = float(region.bbox.x) + float(region.bbox.w) / 2.0
            extra_side = max(pad_x, min(24, int(round(float(region.bbox.h) * 0.25))))
            max_width_ratio = 0.62 if canvas_height > canvas_width else 0.52
            desired_width = max(
                int(x2 - x1),
                int(round(float(region.bbox.w) + extra_side * 2)),
            )
            desired_width = min(int(round(canvas_width * max_width_ratio)), canvas_width, desired_width)
            x1 = int(round(center_x - desired_width / 2.0))
            x2 = x1 + desired_width
        if canvas_height > canvas_width and canvas_height > 0:
            left_lane = float(region.bbox.x) <= float(canvas_width) * 0.12
            right_lane = float(region.bbox.x + region.bbox.w) >= float(canvas_width) * 0.88
            if (left_lane or right_lane) and 0.50 <= center_y_ratio <= 0.78 and 0.30 <= width_ratio <= 0.55:
                extra_bottom = max(pad_bottom, int(round(float(canvas_height) * 0.10)))
                y2 = max(y2, int(round(float(region.bbox.y + region.bbox.h) + extra_bottom)))
                y1 = min(y1, int(round(float(region.bbox.y) - max(pad_top, int(round(float(canvas_height) * 0.02))))))
                desired_width = max(int(x2 - x1), int(round(float(canvas_width) * 0.56)))
                max_stack_width = int(round(float(canvas_width) * 0.62))
                if left_lane:
                    x1 = 0
                    x2 = min(max_stack_width, max(x2, desired_width))
                elif right_lane:
                    x2 = canvas_width
                    x1 = max(0, min(x1, canvas_width - min(max_stack_width, desired_width)))
    if canvas_width > 0:
        x1 = max(0, min(canvas_width - 1, x1))
        x2 = max(x1 + 1, min(canvas_width, x2))
    else:
        x1 = max(0, x1)
        x2 = max(x1 + 1, x2)
    if canvas_height > 0:
        y1 = max(0, min(canvas_height - 1, y1))
        y2 = max(y1 + 1, min(canvas_height, y2))
    else:
        y1 = max(0, y1)
        y2 = max(y1 + 1, y2)
    return TextRemovalRegion(
        id=region.id,
        start_time=max(0.0, float(region.start_time)),
        end_time=max(0.0, float(region.end_time)),
        bbox=TextBBox(x=x1, y=y1, w=max(1, x2 - x1), h=max(1, y2 - y1)),
        confidence=region.confidence,
        text=region.text,
        region=region.region,
    )


def _append_timed_blur_filter(
    filter_parts: list[str],
    source_label: str,
    region: TextRemovalRegion,
    *,
    index: int,
    blur_strength: int,
) -> str:
    prefix = f"tr{index}"
    strength = max(1, min(32, int(blur_strength or 1)))
    enable = _enable_expr(region.start_time, region.end_time)
    filter_parts.append(f"{source_label}split=2[{prefix}clean][{prefix}patchsrc]")
    filter_parts.append(
        f"[{prefix}patchsrc]crop={region.bbox.w}:{region.bbox.h}:{region.bbox.x}:{region.bbox.y},"
        f"boxblur=luma_radius={strength}:luma_power=1:chroma_radius={max(1, strength // 2)}:chroma_power=1"
        f"[{prefix}patch]"
    )
    filter_parts.append(
        f"[{prefix}clean][{prefix}patch]overlay={region.bbox.x}:{region.bbox.y}:enable='{enable}'[{prefix}out]"
    )
    return f"[{prefix}out]"


def _delogo_safe_bbox(bbox: TextBBox, *, canvas_width: int, canvas_height: int) -> tuple[int, int, int, int]:
    x = int(bbox.x)
    y = int(bbox.y)
    w = int(bbox.w)
    h = int(bbox.h)
    if canvas_width > 4:
        right = min(canvas_width - 1, x + w)
        x = max(1, min(canvas_width - 3, x))
        w = max(2, right - x)
    else:
        x = max(0, x)
        w = max(2, w)
    if canvas_height > 4:
        bottom = min(canvas_height - 1, y + h)
        y = max(1, min(canvas_height - 3, y))
        h = max(2, bottom - y)
    else:
        y = max(0, y)
        h = max(2, h)
    return x, y, w, h


def _odd_kernel_size(strength: int) -> int:
    value = max(7, min(99, int(strength or 18) * 2 + 1))
    return value if value % 2 == 1 else value + 1


def _regions_by_frame(
    regions: list[TextRemovalRegion], *, fps: float, frame_count: int
) -> dict[int, list[TextRemovalRegion]]:
    frame_map: dict[int, list[TextRemovalRegion]] = {}
    safe_fps = max(0.001, float(fps or 0.0))
    max_frame_index = max(0, int(frame_count or 0) - 1)
    for region in regions:
        start = max(0, int(float(region.start_time) * safe_fps))
        end = max(start, int(float(region.end_time) * safe_fps))
        if frame_count > 0:
            start = min(start, max_frame_index)
            end = min(end, max_frame_index)
        for frame_index in range(start, end + 1):
            frame_map.setdefault(frame_index, []).append(region)
    return frame_map


def _compact_regions_for_fast_blur(
    regions: list[TextRemovalRegion],
    *,
    canvas_width: int,
    canvas_height: int,
    max_regions: int,
) -> list[TextRemovalRegion]:
    if len(regions) <= max_regions:
        return list(regions)
    width = max(1, int(canvas_width or 0))
    height = max(1, int(canvas_height or 0))
    cell_w = max(1.0, width * 0.28)
    cell_h = max(1.0, height * 0.10)
    grouped: dict[tuple[int, int], list[TextRemovalRegion]] = {}
    for region in regions:
        center_x = region.bbox.x + region.bbox.w / 2.0
        center_y = region.bbox.y + region.bbox.h / 2.0
        key = (int(round(center_x / cell_w)), int(round(center_y / cell_h)))
        grouped.setdefault(key, []).append(region)

    compacted: list[TextRemovalRegion] = []
    cluster_index = 1
    for group in grouped.values():
        current: list[TextRemovalRegion] = []
        for region in sorted(group, key=lambda item: (item.start_time, item.bbox.y, item.bbox.x)):
            if not current:
                current = [region]
                continue
            if _text_regions_can_merge_for_fast_blur(current, region):
                current.append(region)
                continue
            compacted.append(
                _merge_or_keep_text_removal_regions(
                    current, index=cluster_index, canvas_width=width, canvas_height=height
                )
            )
            cluster_index += 1
            current = [region]
        if current:
            compacted.append(
                _merge_or_keep_text_removal_regions(
                    current, index=cluster_index, canvas_width=width, canvas_height=height
                )
            )
            cluster_index += 1
    compacted.sort(key=lambda item: (_region_importance(item), item.start_time), reverse=True)
    selected = sorted(
        compacted[: max(1, int(max_regions or 1))], key=lambda item: (item.start_time, item.bbox.y, item.bbox.x)
    )
    return selected


def _merge_or_keep_text_removal_regions(
    regions: list[TextRemovalRegion],
    *,
    index: int,
    canvas_width: int,
    canvas_height: int,
) -> TextRemovalRegion:
    if len(regions) == 1:
        return regions[0]
    return _merge_text_removal_regions(regions, index=index, canvas_width=canvas_width, canvas_height=canvas_height)


def _text_regions_can_merge_for_fast_blur(group: list[TextRemovalRegion], candidate: TextRemovalRegion) -> bool:
    group_start = min(item.start_time for item in group)
    group_end = max(item.end_time for item in group)
    if group_end <= group_start or candidate.end_time <= candidate.start_time:
        return False
    temporal_gap = float(candidate.start_time) - float(group_end)
    if temporal_gap > 0.05:
        return False
    overlap = min(group_end, candidate.end_time) - max(group_start, candidate.start_time)
    candidate_duration = max(0.001, float(candidate.end_time) - float(candidate.start_time))
    group_duration = max(0.001, float(group_end) - float(group_start))
    if overlap < max(0.08, min(candidate_duration, group_duration) * 0.25):
        return False
    merged_start = min(group_start, candidate.start_time)
    merged_end = max(group_end, candidate.end_time)
    if merged_end - merged_start > 4.0:
        return False

    min_y = min([item.bbox.y for item in group] + [candidate.bbox.y])
    max_y = max([item.bbox.y + item.bbox.h for item in group] + [candidate.bbox.y + candidate.bbox.h])
    merged_height = max_y - min_y
    max_height = max([item.bbox.h for item in group] + [candidate.bbox.h])
    if merged_height > max(150, int(max_height * 1.75)):
        return False
    group_center = sum(item.bbox.y + item.bbox.h / 2.0 for item in group) / len(group)
    candidate_center = candidate.bbox.y + candidate.bbox.h / 2.0
    return not abs(candidate_center - group_center) > max(60, max_height * 0.75)


def _merge_text_removal_regions(
    regions: list[TextRemovalRegion],
    *,
    index: int,
    canvas_width: int,
    canvas_height: int,
) -> TextRemovalRegion:
    first = regions[0]
    x1 = min(item.bbox.x for item in regions)
    y1 = min(item.bbox.y for item in regions)
    x2 = max(item.bbox.x + item.bbox.w for item in regions)
    y2 = max(item.bbox.y + item.bbox.h for item in regions)
    if canvas_width > 0:
        x1 = max(0, min(canvas_width - 1, x1))
        x2 = max(x1 + 1, min(canvas_width, x2))
    if canvas_height > 0:
        y1 = max(0, min(canvas_height - 1, y1))
        y2 = max(y1 + 1, min(canvas_height, y2))
    return TextRemovalRegion(
        id=f"blur_cluster_{index:03d}",
        start_time=min(item.start_time for item in regions),
        end_time=max(item.end_time for item in regions),
        bbox=TextBBox(x=int(x1), y=int(y1), w=max(1, int(x2 - x1)), h=max(1, int(y2 - y1))),
        confidence=max(item.confidence for item in regions),
        text=first.text,
    )


def _region_importance(region: TextRemovalRegion) -> float:
    duration = max(0.0, float(region.end_time) - float(region.start_time))
    area = max(1, int(region.bbox.w) * int(region.bbox.h))
    return duration * 2.0 + min(8.0, area / 5000.0)


def _is_safe_blur_region(region: TextRemovalRegion, *, canvas_width: int, canvas_height: int) -> bool:
    width = max(1, int(canvas_width or 0))
    height = max(1, int(canvas_height or 0))
    if width <= 1 or height <= 1:
        return True
    if width < 240 or height < 180:
        return True
    bbox = region.bbox
    width_ratio = max(0.0, float(bbox.w) / float(width))
    height_ratio = max(0.0, float(bbox.h) / float(height))
    area_ratio = width_ratio * height_ratio
    if str(region.text or "").strip() and area_ratio <= 0.09 and width_ratio <= 0.55 and height_ratio <= 0.34:
        return True
    if area_ratio > 0.10:
        return False
    if width_ratio > 0.88 and height_ratio > 0.11:
        return False
    if width_ratio > 0.70 and height_ratio > 0.16:
        return False
    return not height_ratio > 0.22


def _is_safe_text_removal_region(region: TextRemovalRegion, *, canvas_width: int, canvas_height: int) -> bool:
    expanded_subtitle_cover = _looks_like_expanded_subtitle_cover_region(
        region,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
    )
    expanded_subtitle_stack = _looks_like_expanded_subtitle_stack_region(
        region,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
    )
    if not _is_safe_blur_region(region, canvas_width=canvas_width, canvas_height=canvas_height) and (
        not expanded_subtitle_cover
        and not expanded_subtitle_stack
        and not _looks_like_wide_subtitle_text_region(
            region,
            canvas_width=canvas_width,
            canvas_height=canvas_height,
        )
    ):
        return False
    if str(region.text or "").strip():
        return True
    width = max(1, int(canvas_width or 0))
    height = max(1, int(canvas_height or 0))
    if width <= 1 or height <= 1:
        return True
    if expanded_subtitle_cover or expanded_subtitle_stack:
        return True
    width_ratio = max(0.0, float(region.bbox.w) / float(width))
    height_ratio = max(0.0, float(region.bbox.h) / float(height))
    area_ratio = width_ratio * height_ratio
    if height_ratio > 0.14:
        return False
    if area_ratio > 0.08 and height_ratio > 0.10:
        return False
    return not (width_ratio > 0.9 and height_ratio > 0.07)


def _is_safe_blank_visual_text_region(region: TextRemovalRegion, *, canvas_width: int, canvas_height: int) -> bool:
    name = str(region.region or "").strip().lower()
    if name not in {"subtitle", "bottom", "watermark_center", "watermark_right"}:
        return False
    width = max(1, int(canvas_width or 0))
    height = max(1, int(canvas_height or 0))
    if width <= 1 or height <= 1:
        return True
    bbox = region.bbox
    width_ratio = max(0.0, float(bbox.w) / float(width))
    height_ratio = max(0.0, float(bbox.h) / float(height))
    area_ratio = width_ratio * height_ratio
    center_y_ratio = (float(bbox.y) + float(bbox.h) / 2.0) / float(height)
    portrait = height > width

    if portrait:
        if center_y_ratio < 0.66:
            return False
        if name in {"watermark_center", "watermark_right"}:
            return center_y_ratio >= 0.82 and height_ratio <= 0.09 and area_ratio <= 0.055
        return height_ratio <= 0.13 and area_ratio <= 0.09

    if name in {"watermark_center", "watermark_right"}:
        return center_y_ratio >= 0.70 and height_ratio <= 0.12 and area_ratio <= 0.08
    return center_y_ratio >= 0.58 and height_ratio <= 0.18 and area_ratio <= 0.14

def _looks_like_wide_subtitle_text_region(region: TextRemovalRegion, *, canvas_width: int, canvas_height: int) -> bool:
    text = str(region.text or "").strip()
    if not text:
        return False
    name = str(region.region or "").strip().lower()
    if name not in {"subtitle", "bottom"}:
        return False
    width = max(1, int(canvas_width or 0))
    height = max(1, int(canvas_height or 0))
    if width <= 1 or height <= 1:
        return True
    bbox = region.bbox
    width_ratio = max(0.0, float(bbox.w) / float(width))
    height_ratio = max(0.0, float(bbox.h) / float(height))
    area_ratio = width_ratio * height_ratio
    center_y_ratio = (float(bbox.y) + float(bbox.h) / 2.0) / float(height)
    return (
        0.35 <= width_ratio <= 0.82 and height_ratio <= 0.28 and area_ratio <= 0.19 and 0.58 <= center_y_ratio <= 0.98
    )


def _looks_like_subtitle_band_region(region: TextRemovalRegion, *, canvas_width: int, canvas_height: int) -> bool:
    width = max(1, int(canvas_width or 0))
    height = max(1, int(canvas_height or 0))
    if width <= 1 or height <= 1:
        return False
    bbox = region.bbox
    width_ratio = max(0.0, float(bbox.w) / float(width))
    height_ratio = max(0.0, float(bbox.h) / float(height))
    center_y_ratio = (float(bbox.y) + float(bbox.h) / 2.0) / float(height)
    if width_ratio < 0.14 or width_ratio > 0.84:
        return False
    if height_ratio <= 0.0 or height_ratio > 0.10:
        return False
    return 0.44 <= center_y_ratio <= 0.84


def _looks_like_raw_subtitle_stack_region(region: TextRemovalRegion, *, canvas_width: int, canvas_height: int) -> bool:
    name = str(region.region or "").strip().lower()
    if name not in {"subtitle", "bottom"} or str(region.text or "").strip():
        return False
    width = max(1, int(canvas_width or 0))
    height = max(1, int(canvas_height or 0))
    if width <= 1 or height <= 1 or height <= width:
        return False
    bbox = region.bbox
    width_ratio = max(0.0, float(bbox.w) / float(width))
    height_ratio = max(0.0, float(bbox.h) / float(height))
    center_y_ratio = (float(bbox.y) + float(bbox.h) / 2.0) / float(height)
    edge_lane = float(bbox.x) <= float(width) * 0.14 or float(bbox.x + bbox.w) >= float(width) * 0.86
    return edge_lane and 0.28 <= width_ratio <= 0.72 and 0.10 < height_ratio <= 0.23 and 0.48 <= center_y_ratio <= 0.82


def _looks_like_expanded_subtitle_cover_region(
    region: TextRemovalRegion, *, canvas_width: int, canvas_height: int
) -> bool:
    name = str(region.region or "").strip().lower()
    if name not in {"subtitle", "bottom", "watermark_center", "watermark_right"}:
        return False
    width = max(1, int(canvas_width or 0))
    height = max(1, int(canvas_height or 0))
    if width <= 1 or height <= 1:
        return False
    bbox = region.bbox
    width_ratio = max(0.0, float(bbox.w) / float(width))
    height_ratio = max(0.0, float(bbox.h) / float(height))
    area_ratio = width_ratio * height_ratio
    center_y_ratio = (float(bbox.y) + float(bbox.h) / 2.0) / float(height)
    landscape = width >= height
    max_height_ratio = 0.18 if landscape else 0.16
    max_area_ratio = 0.13 if landscape else 0.12
    max_center_y_ratio = 0.94 if landscape else 0.86
    min_center_y_ratio = 0.42
    if not landscape and name in {"watermark_center", "watermark_right"}:
        min_center_y_ratio = 0.58
    return (
        0.14 <= width_ratio <= 0.90
        and 0.0 < height_ratio <= max_height_ratio
        and area_ratio <= max_area_ratio
        and min_center_y_ratio <= center_y_ratio <= max_center_y_ratio
    )


def _looks_like_expanded_subtitle_stack_region(
    region: TextRemovalRegion, *, canvas_width: int, canvas_height: int
) -> bool:
    name = str(region.region or "").strip().lower()
    if name not in {"subtitle", "bottom"}:
        return False
    width = max(1, int(canvas_width or 0))
    height = max(1, int(canvas_height or 0))
    if width <= 1 or height <= 1 or height <= width:
        return False
    bbox = region.bbox
    width_ratio = max(0.0, float(bbox.w) / float(width))
    height_ratio = max(0.0, float(bbox.h) / float(height))
    area_ratio = width_ratio * height_ratio
    center_y_ratio = (float(bbox.y) + float(bbox.h) / 2.0) / float(height)
    edge_lane = float(bbox.x) <= float(width) * 0.08 or float(bbox.x + bbox.w) >= float(width) * 0.92
    return (
        edge_lane
        and 0.28 <= width_ratio <= 0.72
        and 0.14 < height_ratio <= 0.31
        and area_ratio <= 0.20
        and 0.48 <= center_y_ratio <= 0.86
    )


def _apply_frame_blur(frame: Any, bbox: TextBBox, *, kernel: int) -> None:
    try:
        import cv2
    except Exception:  # pragma: no cover
        return
    height, width = frame.shape[:2]
    x1 = max(0, min(width - 1, int(bbox.x)))
    y1 = max(0, min(height - 1, int(bbox.y)))
    x2 = max(x1 + 1, min(width, int(bbox.x) + int(bbox.w)))
    y2 = max(y1 + 1, min(height, int(bbox.y) + int(bbox.h)))
    if x2 <= x1 or y2 <= y1:
        return
    patch = frame[y1:y2, x1:x2]
    if patch.size == 0:
        return
    patch_height, patch_width = patch.shape[:2]
    scale = _blur_downscale_factor(patch_width, patch_height)
    if scale < 1.0:
        small_width = max(2, int(patch_width * scale))
        small_height = max(2, int(patch_height * scale))
        small = cv2.resize(patch, (small_width, small_height), interpolation=cv2.INTER_AREA)
        small_kernel = _odd_kernel_size(max(3, int(kernel * scale / 2)))
        blurred_small = cv2.GaussianBlur(small, (small_kernel, small_kernel), 0)
        blurred_small = cv2.GaussianBlur(blurred_small, (small_kernel, small_kernel), 0)
        frame[y1:y2, x1:x2] = cv2.resize(blurred_small, (patch_width, patch_height), interpolation=cv2.INTER_LINEAR)
        return
    blurred = cv2.GaussianBlur(patch, (kernel, kernel), 0)
    blurred = cv2.GaussianBlur(blurred, (kernel, kernel), 0)
    frame[y1:y2, x1:x2] = blurred


def _apply_frame_inpaint(frame: Any, bbox: TextBBox) -> None:
    try:
        import cv2
        import numpy as np
    except Exception:  # pragma: no cover
        return
    height, width = frame.shape[:2]
    x1 = max(0, min(width - 1, int(bbox.x)))
    y1 = max(0, min(height - 1, int(bbox.y)))
    x2 = max(x1 + 1, min(width, int(bbox.x) + int(bbox.w)))
    y2 = max(y1 + 1, min(height, int(bbox.y) + int(bbox.h)))
    if x2 <= x1 or y2 <= y1:
        return
    context = max(12, min(42, int(max(x2 - x1, y2 - y1) * 0.18)))
    cx1 = max(0, x1 - context)
    cy1 = max(0, y1 - context)
    cx2 = min(width, x2 + context)
    cy2 = min(height, y2 + context)
    patch = frame[cy1:cy2, cx1:cx2]
    if patch.size == 0:
        return
    mask = np.zeros(patch.shape[:2], dtype="uint8")
    mask[y1 - cy1 : y2 - cy1, x1 - cx1 : x2 - cx1] = 255
    radius = max(3, min(9, context // 4))
    try:
        inpainted = cv2.inpaint(patch, mask, radius, cv2.INPAINT_TELEA)
    except Exception:
        return
    frame[cy1:cy2, cx1:cx2] = inpainted


def _blur_downscale_factor(width: int, height: int) -> float:
    area = max(0, int(width or 0) * int(height or 0))
    if area >= 180_000:
        return 0.18
    if area >= 60_000:
        return 0.32
    if area > 20_000:
        return 0.50
    return 1.0


def _parse_ffmpeg_progress_seconds(line: str) -> float | None:
    text = str(line or "").strip()
    if text.startswith("out_time_ms="):
        raw = text.split("=", 1)[1].strip()
        try:
            return max(0.0, float(raw) / 1_000_000.0)
        except ValueError:
            return None
    if text.startswith("out_time="):
        return _parse_ffmpeg_time(text.split("=", 1)[1].strip())
    marker = "time="
    if marker in text:
        return _parse_ffmpeg_time(text.split(marker, 1)[1].split(" ", 1)[0].strip())
    return None


def _parse_ffmpeg_time(value: str) -> float | None:
    parts = str(value or "").strip().split(":")
    if len(parts) != 3:
        return None
    try:
        hours = float(parts[0])
        minutes = float(parts[1])
        seconds = float(parts[2])
    except ValueError:
        return None
    return max(0.0, hours * 3600.0 + minutes * 60.0 + seconds)


def _is_ffmpeg_status_line(line: str) -> bool:
    lowered = str(line or "").strip().lower()
    if (
        not lowered
        or "=" in lowered
        and lowered.split("=", 1)[0]
        in {
            "frame",
            "fps",
            "stream",
            "bitrate",
            "total_size",
            "out_time_us",
            "out_time_ms",
            "out_time",
            "dup_frames",
            "drop_frames",
            "speed",
            "progress",
        }
    ):
        return False
    return "error" in lowered or "invalid" in lowered or "failed" in lowered or "warning" in lowered


class _suppress_broken_pipe:
    def __enter__(self):
        return None

    def __exit__(self, exc_type, exc, tb):
        return exc_type in {BrokenPipeError, OSError}


def _enable_expr(start_time: float, end_time: float) -> str:
    start = max(0.0, float(start_time or 0.0))
    end = max(start + 0.001, float(end_time or 0.0))
    return f"between(t,{start:.3f},{end:.3f})"


def _safe_ffmpeg_color(value: str) -> str:
    cleaned = str(value or "black").strip()
    if cleaned.startswith("#") and len(cleaned) == 7:
        return "0x" + cleaned[1:]
    return "".join(char for char in cleaned if char.isalnum() or char in "_") or "black"
