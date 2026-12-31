from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import subprocess
import time
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from threading import Event, Thread
from typing import Any

from app.core.models.errors import AppError, OperationCancelledError, ValidationError
from app.core.models.media import MediaMetadata
from app.core.services.process_control import (
    cleanup_partial_output,
    new_process_group_popen_kwargs,
    terminate_process_tree,
)

logger = logging.getLogger(__name__)


VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".flv", ".wmv"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus"}
KNOWN_MEDIA_EXTENSIONS = VIDEO_EXTENSIONS | AUDIO_EXTENSIONS
DEFAULT_PROBE_CACHE_SIZE = 32


FFPROBE_METADATA_ENTRIES = (
    "format=duration,format_name,bit_rate:"
    "stream=index,codec_type,codec_name,width,height,avg_frame_rate,r_frame_rate,duration,"
    "sample_rate,channels,channel_layout:"
    "stream_tags=language,title"
)


class FfmpegService:
    def __init__(
        self,
        ffmpeg_path: str = "ffmpeg",
        ffprobe_path: str = "ffprobe",
        *,
        probe_cache_limit: int = DEFAULT_PROBE_CACHE_SIZE,
    ):
        self.ffmpeg_path = ffmpeg_path
        self.ffprobe_path = ffprobe_path
        self._probe_cache_limit = max(0, int(probe_cache_limit))
        self._probe_cache: OrderedDict[tuple[str, int, int], MediaMetadata] = OrderedDict()

    def check_binary(self, binary: str) -> bool:
        if Path(binary).exists():
            return True
        return shutil.which(binary) is not None

    def validate(self) -> None:
        missing = []
        if not self.check_binary(self.ffmpeg_path):
            missing.append(self.ffmpeg_path)
        if not self.check_binary(self.ffprobe_path):
            missing.append(self.ffprobe_path)
        if missing:
            raise ValidationError(f"Thiếu chương trình xử lý media: {', '.join(missing)}")

    def probe_json(self, path: str, timeout: int = 60, *, compact: bool = True) -> dict[str, Any]:
        source = self.validate_input_file(path, min_size_bytes=1)
        args = [
            self.ffprobe_path,
            "-v",
            "error",
            "-hide_banner",
            "-show_format",
            "-show_streams",
        ]
        if compact:
            args.extend(["-show_entries", FFPROBE_METADATA_ENTRIES])
        args.extend(["-of", "json", str(source)])
        logger.info("Lệnh ffprobe: %s", subprocess.list2cmdline(args))
        started_at = time.monotonic()
        try:
            completed = subprocess.run(
                args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise ValidationError(f"Không tìm thấy ffprobe: {self.ffprobe_path}") from exc
        except subprocess.TimeoutExpired as exc:
            raise AppError(f"ffprobe quá thời gian chờ sau {timeout}s") from exc
        stdout = completed.stdout or ""
        stderr = completed.stderr or ""
        if completed.returncode != 0:
            raise AppError("ffprobe chạy thất bại", details=(stderr or stdout).strip())
        if not stdout.strip():
            raise AppError(
                "ffprobe không trả về JSON metadata",
                details=(stderr.strip() or "stdout rỗng; hãy kiểm tra file video hoặc đường dẫn ffprobe"),
            )
        try:
            data = json.loads(stdout)
        except (json.JSONDecodeError, TypeError) as exc:
            raise AppError("Không đọc được kết quả ffprobe", details=stdout[:1000]) from exc
        logger.info("ffprobe đọc metadata trong %.2fs", time.monotonic() - started_at)
        return data

    def probe(self, path: str) -> MediaMetadata:
        source = self.validate_input_file(path, min_size_bytes=1)
        cache_key = self._probe_cache_key(source)
        cached = self._probe_cache.get(cache_key)
        if cached is not None:
            self._probe_cache.move_to_end(cache_key)
            logger.info("Dùng cache metadata ffprobe: %s", source)
            return self._copy_metadata(cached)
        metadata = MediaMetadata.from_ffprobe(str(source), self.probe_json(str(source)))
        self.validate_media_metadata(metadata, require_video=False)
        self._store_probe_cache(cache_key, metadata)
        return self._copy_metadata(metadata)

    def probe_video(self, path: str, *, require_audio: bool = False) -> MediaMetadata:
        metadata = self.probe(path)
        self.validate_media_metadata(metadata, require_video=True, require_audio=require_audio)
        return metadata

    def clear_probe_cache(self) -> None:
        self._probe_cache.clear()

    def _probe_cache_key(self, source: Path) -> tuple[str, int, int]:
        stat = source.stat()
        return (str(source.resolve()), int(stat.st_size), int(stat.st_mtime_ns))

    def _store_probe_cache(self, key: tuple[str, int, int], metadata: MediaMetadata) -> None:
        if self._probe_cache_limit <= 0:
            return
        path_key = key[0]
        for existing_key in list(self._probe_cache.keys()):
            if existing_key[0] == path_key and existing_key != key:
                self._probe_cache.pop(existing_key, None)
        self._probe_cache[key] = self._copy_metadata(metadata)
        self._probe_cache.move_to_end(key)
        while len(self._probe_cache) > self._probe_cache_limit:
            self._probe_cache.popitem(last=False)

    def _copy_metadata(self, metadata: MediaMetadata) -> MediaMetadata:
        return MediaMetadata.from_dict(metadata.to_dict())

    def probe_duration(self, path: str) -> float | None:
        with contextlib.suppress(Exception):
            return float(self.probe(path).duration)
        return None

    def probe_audio_details(self, path: str, *, include_volume: bool = True) -> dict[str, Any]:
        data = self.probe_json(path)
        stream = next((item for item in data.get("streams") or [] if item.get("codec_type") == "audio"), {})
        format_data = data.get("format") or {}
        details: dict[str, Any] = {
            "path": path,
            "duration": self._to_float(format_data.get("duration")),
            "bitrate": self._to_int(format_data.get("bit_rate")),
            "sample_rate": self._to_int(stream.get("sample_rate")),
            "channels": self._to_int(stream.get("channels")),
            "channel_layout": stream.get("channel_layout") or "",
            "codec": stream.get("codec_name") or "",
        }
        if include_volume:
            details.update(self.detect_volume(path))
        else:
            details.update({"mean_volume_db": None, "max_volume_db": None})
        return details

    def detect_volume(self, path: str, timeout: int = 120) -> dict[str, float | None]:
        source = Path(path)
        if not source.exists():
            return {"mean_volume_db": None, "max_volume_db": None}
        sink = "NUL" if os.name == "nt" else "/dev/null"
        args = [
            self.ffmpeg_path,
            "-hide_banner",
            "-i",
            str(source),
            "-af",
            "volumedetect",
            "-f",
            "null",
            sink,
        ]
        logger.info("Lệnh ffmpeg đo volume: %s", subprocess.list2cmdline(args))
        try:
            completed = subprocess.run(
                args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except Exception:
            logger.debug("ffmpeg volume probe failed", exc_info=True)
            return {"mean_volume_db": None, "max_volume_db": None}
        output = "\n".join(filter(None, [completed.stdout, completed.stderr]))
        return {
            "mean_volume_db": self._extract_volume(output, "mean_volume"),
            "max_volume_db": self._extract_volume(output, "max_volume"),
        }

    def run_command(
        self,
        args: list[str],
        *,
        on_stderr: Callable[[str], None] | None = None,
        cancel_event: Event | None = None,
        timeout: int | None = None,
    ) -> int:
        logger.info("Lệnh ffmpeg: %s", subprocess.list2cmdline(args))
        try:
            process = subprocess.Popen(
                args,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                # Tách ffmpeg ra nhóm tiến trình riêng để có thể hạ CẢ cây tiến
                # trình con khi hủy (tránh ffmpeg "mồ côi" trên Windows).
                **new_process_group_popen_kwargs(),
            )
        except FileNotFoundError as exc:
            if getattr(exc, "winerror", None) == 206:
                raise ValidationError(
                    "Lệnh ffmpeg quá dài trên Windows. Hãy giảm số input hoặc ghép theo nhiều lô nhỏ."
                ) from exc
            raise ValidationError(f"Không tìm thấy ffmpeg: {args[0]}") from exc

        # Watchdog: theo dõi cancel_event ở luồng riêng để hủy được NGAY cả khi
        # ffmpeg đang bận và không in ra stderr (vòng đọc stderr sẽ bị chặn).
        cancelled = Event()
        stop_watchdog = Event()
        watchdog: Thread | None = None
        if cancel_event is not None:

            def _watch_cancel() -> None:
                while True:
                    if cancel_event.is_set():
                        cancelled.set()
                        terminate_process_tree(process)
                        return
                    if process.poll() is not None:
                        return
                    # Thoát khi tiến trình đã xong bình thường (không phải do hủy).
                    if stop_watchdog.is_set():
                        return
                    # Poll nhanh để phản hồi nút Dừng gần như tức thời.
                    if cancel_event.wait(0.1):
                        cancelled.set()
                        terminate_process_tree(process)
                        return

            watchdog = Thread(target=_watch_cancel, name="ffmpeg-cancel-watch", daemon=True)
            watchdog.start()

        stderr_tail: list[str] = []
        try:
            assert process.stderr is not None
            for line in process.stderr:
                if cancelled.is_set() or (cancel_event is not None and cancel_event.is_set()):
                    break
                clean = line.rstrip()
                stderr_tail.append(clean)
                if len(stderr_tail) > 120:
                    del stderr_tail[: len(stderr_tail) - 120]
                logger.info("ffmpeg: %s", clean)
                if on_stderr:
                    on_stderr(clean)
            return_code = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            terminate_process_tree(process)
            cleanup_partial_output(args)
            raise AppError("Lệnh ffmpeg quá thời gian chờ") from exc
        finally:
            if watchdog is not None:
                # Dừng watchdog mà KHÔNG bật cờ "cancelled" (tránh báo hủy nhầm khi
                # tiến trình thực ra đã chạy xong bình thường).
                stop_watchdog.set()
                watchdog.join(timeout=1)

        # Phân biệt rõ "bị người dùng hủy" với "ffmpeg lỗi thật": khi đã hủy,
        # tiến trình thường thoát với mã != 0, nhưng đây KHÔNG phải lỗi — raise
        # OperationCancelledError để batch_queue đánh dấu CANCELLED chứ không FAILED.
        if cancelled.is_set() or (cancel_event is not None and cancel_event.is_set()):
            terminate_process_tree(process)
            cleanup_partial_output(args)
            raise OperationCancelledError("Lệnh ffmpeg đã bị người dùng hủy")

        if return_code != 0:
            raise AppError(
                f"ffmpeg chạy thất bại với mã thoát {return_code}",
                details="\n".join(stderr_tail[-20:]) if stderr_tail else None,
            )
        return return_code

    def _extract_volume(self, text: str, key: str) -> float | None:
        marker = f"{key}:"
        for line in text.splitlines():
            if marker not in line:
                continue
            raw_value = line.split(marker, 1)[1].strip().split(" ", 1)[0].replace("dB", "")
            with contextlib.suppress(ValueError):
                return float(raw_value)
        return None

    def _to_float(self, value: Any) -> float | None:
        with contextlib.suppress(TypeError, ValueError):
            return float(value)
        return None

    def _to_int(self, value: Any) -> int | None:
        with contextlib.suppress(TypeError, ValueError):
            return int(value)
        return None

    def validate_input_file(
        self,
        path: str,
        *,
        known_media_only: bool = False,
        min_size_bytes: int = 32,
    ) -> Path:
        if not str(path or "").strip():
            raise ValidationError("Chưa chọn file video đầu vào.")
        source = Path(path).expanduser()
        if not source.exists():
            raise ValidationError(f"File video không tồn tại: {path}")
        if not source.is_file():
            raise ValidationError(f"Đường dẫn không phải file video: {path}")
        if source.stat().st_size < max(0, int(min_size_bytes)):
            raise ValidationError(f"File video rỗng hoặc quá nhỏ để xử lý: {path}")
        if known_media_only and source.suffix.lower() not in KNOWN_MEDIA_EXTENSIONS:
            supported = ", ".join(sorted(VIDEO_EXTENSIONS))
            raise ValidationError(
                f"Định dạng file không được hỗ trợ: {source.suffix or '(không có đuôi file)'}. "
                f"Hãy chọn video thuộc một trong các định dạng: {supported}."
            )
        return source

    def validate_media_metadata(
        self,
        metadata: MediaMetadata,
        *,
        require_video: bool = True,
        require_audio: bool = False,
        min_duration_seconds: float = 0.05,
    ) -> None:
        video_streams = metadata.video_streams or []
        audio_streams = metadata.audio_streams or []
        if require_video and not metadata.has_video:
            raise ValidationError("File đã chọn không có luồng video hợp lệ.")
        if metadata.has_video and not any(self._valid_codec(stream.codec) for stream in video_streams):
            raise ValidationError(
                "Không đọc được codec video hợp lệ. File có thể hỏng hoặc dùng codec không được hỗ trợ."
            )
        if metadata.has_video and (
            not metadata.width or not metadata.height or int(metadata.width) <= 0 or int(metadata.height) <= 0
        ):
            raise ValidationError("Không đọc được độ phân giải video. File có thể hỏng hoặc codec không được hỗ trợ.")
        if metadata.duration <= 0 or metadata.duration < min_duration_seconds:
            raise ValidationError("Không đọc được thời lượng media hợp lệ. File có thể hỏng, rỗng hoặc sai định dạng.")
        if require_audio and not audio_streams:
            raise ValidationError("Video không có luồng audio. Chức năng STT/lồng tiếng cần audio đầu vào.")
        if require_audio and not any(self._valid_codec(stream.codec) for stream in audio_streams):
            raise ValidationError(
                "Không đọc được codec audio hợp lệ. File có thể hỏng hoặc codec audio không được hỗ trợ."
            )

    def _valid_codec(self, codec: str | None) -> bool:
        return bool(str(codec or "").strip()) and str(codec or "").strip().lower() not in {"unknown", "none", "n/a"}
