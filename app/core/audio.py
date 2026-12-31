from __future__ import annotations

import logging
import subprocess
from collections.abc import Callable
from pathlib import Path
from threading import Event

logger = logging.getLogger("ai_video_factory.audio")
LOUDNORM_FILTER = "loudnorm=I=-16:LRA=11:TP=-1.5"
LIMITER_FILTER = "alimiter=limit=0.95"


class AudioProcessor:
    def __init__(self, ffmpeg_path: str = "ffmpeg"):
        self.ffmpeg_path = ffmpeg_path

    def extract_audio(
        self,
        input_path: str,
        output_path: str,
        *,
        sample_rate: int = 16000,
        cancel_event: Event | None = None,
        on_log: Callable[[str], None] | None = None,
    ) -> str:
        if not Path(input_path).exists():
            raise FileNotFoundError(f"Không tìm thấy video đầu vào: {input_path}")
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        args = [
            self.ffmpeg_path,
            "-y",
            "-hide_banner",
            "-i",
            input_path,
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(sample_rate),
            "-c:a",
            "pcm_s16le",
            output_path,
        ]
        stderr_tail = self._run(args, cancel_event=cancel_event, on_log=on_log)
        output = Path(output_path)
        if not output.exists() or output.stat().st_size <= 44:
            detail = "\n".join(stderr_tail[-20:])
            message = f"FFmpeg không tạo được audio 16 kHz: {output_path}"
            if detail:
                message = f"{message}\n{detail}"
            raise RuntimeError(message)
        return output_path

    def mix_voice(
        self,
        input_video: str,
        voice_path: str,
        output_path: str,
        *,
        original_volume: float = 0.25,
        voice_volume: float = 1.0,
        cancel_event: Event | None = None,
        on_log: Callable[[str], None] | None = None,
    ) -> str:
        if not Path(input_video).exists():
            raise FileNotFoundError(f"Không tìm thấy video đầu vào: {input_video}")
        if not Path(voice_path).exists():
            raise FileNotFoundError(f"Không tìm thấy audio lồng tiếng: {voice_path}")
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        graph = (
            f"[0:a]aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"volume={original_volume:.3f}[orig];"
            f"[1:a]aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"volume={voice_volume:.3f}[voice];"
            f"[orig][voice]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0,"
            f"{LOUDNORM_FILTER},{LIMITER_FILTER},aresample=48000:async=0,"
            "aformat=sample_fmts=fltp:channel_layouts=stereo[aout]"
        )
        args = [
            self.ffmpeg_path,
            "-y",
            "-hide_banner",
            "-i",
            input_video,
            "-i",
            voice_path,
            "-filter_complex",
            graph,
            "-map",
            "0:v:0",
            "-map",
            "[aout]",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            output_path,
        ]
        self._run(args, cancel_event=cancel_event, on_log=on_log)
        return output_path

    def _run(
        self,
        args: list[str],
        *,
        cancel_event: Event | None,
        on_log: Callable[[str], None] | None,
    ) -> list[str]:
        logger.info("Run FFmpeg audio command: %s", subprocess.list2cmdline(args))
        process = subprocess.Popen(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        assert process.stderr is not None
        stderr_tail: list[str] = []
        for line in process.stderr:
            if cancel_event and cancel_event.is_set():
                process.terminate()
                raise RuntimeError("Đã hủy xử lý audio.")
            clean = line.rstrip()
            stderr_tail.append(clean)
            stderr_tail = stderr_tail[-80:]
            if on_log:
                on_log(clean)
        return_code = process.wait()
        if return_code != 0:
            raise RuntimeError("\n".join(stderr_tail[-20:]) or f"FFmpeg lỗi mã {return_code}")
        return stderr_tail
