from __future__ import annotations

import subprocess
from pathlib import Path


class FrameExtractor:
    def __init__(self, ffmpeg_path: str = "ffmpeg"):
        self.ffmpeg_path = ffmpeg_path

    def extract_frame(
        self, input_path: str, output_path: str, *, timestamp: float = 0.0, timeout_seconds: int = 30
    ) -> str:
        source = Path(input_path)
        if not source.exists():
            raise FileNotFoundError(f"Không tìm thấy video/ảnh: {input_path}")
        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        args = [
            self.ffmpeg_path,
            "-y",
            "-nostdin",
            "-hide_banner",
            "-ss",
            f"{max(0.0, timestamp):.3f}",
            "-i",
            str(source),
            "-frames:v",
            "1",
            "-update",
            "1",
            "-q:v",
            "2",
            str(output),
        ]
        try:
            completed = subprocess.run(
                args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=max(5, int(timeout_seconds or 30)),
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"FFmpeg trích frame quá thời gian chờ tại {timestamp:.2f}s.") from exc
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr.strip() or "Trích frame thất bại.")
        if not output.exists() or output.stat().st_size <= 0:
            raise RuntimeError(f"FFmpeg không tạo frame: {output}")
        return str(output)

    def extract_last_frame(self, input_path: str, output_path: str, *, timeout_seconds: int = 30) -> str:
        source = Path(input_path)
        if not source.exists():
            raise FileNotFoundError(f"Không tìm thấy video: {input_path}")
        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        args = [
            self.ffmpeg_path,
            "-y",
            "-nostdin",
            "-hide_banner",
            "-sseof",
            "-0.1",
            "-i",
            str(source),
            "-frames:v",
            "1",
            "-update",
            "1",
            "-q:v",
            "2",
            str(output),
        ]
        try:
            completed = subprocess.run(
                args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=max(5, int(timeout_seconds or 30)),
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("FFmpeg trích frame cuối quá thời gian chờ.") from exc
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr.strip() or "Trích frame cuối thất bại.")
        if not output.exists() or output.stat().st_size <= 0:
            raise RuntimeError(f"FFmpeg không tạo frame cuối: {output}")
        return str(output)

    def extract_frames(
        self,
        input_path: str,
        output_dir: str,
        *,
        fps: float = 0.2,
        start_time: float = 0.0,
        duration: float = 0.0,
        timeout_seconds: int = 120,
    ) -> list[str]:
        if not Path(input_path).exists():
            raise FileNotFoundError(f"Không tìm thấy video: {input_path}")
        Path(output_dir).mkdir(parents=True, exist_ok=True)
        pattern = str(Path(output_dir) / "frame_%05d.jpg")
        args = [self.ffmpeg_path, "-y", "-nostdin", "-hide_banner"]
        if start_time and start_time > 0:
            args.extend(["-ss", f"{max(0.0, float(start_time)):.3f}"])
        args.extend(["-i", input_path])
        if duration and duration > 0:
            args.extend(["-t", f"{max(0.05, float(duration)):.3f}"])
        args.extend(["-vf", f"fps={max(0.001, float(fps or 0.2)):.6f}", "-q:v", "2", pattern])
        try:
            completed = subprocess.run(
                args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=max(5, int(timeout_seconds or 120)),
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("FFmpeg trích frame hàng loạt quá thời gian chờ.") from exc
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr.strip() or "Trích frame thất bại.")
        return [str(path) for path in sorted(Path(output_dir).glob("frame_*.jpg"))]

    def extract_all_frames(
        self,
        input_path: str,
        output_dir: str,
        *,
        timeout_seconds: int = 120,
    ) -> list[str]:
        if not Path(input_path).exists():
            raise FileNotFoundError(f"Khong tim thay video: {input_path}")
        Path(output_dir).mkdir(parents=True, exist_ok=True)
        pattern = str(Path(output_dir) / "frame_%06d.jpg")
        args = [
            self.ffmpeg_path,
            "-y",
            "-nostdin",
            "-hide_banner",
            "-i",
            input_path,
            "-vsync",
            "0",
            "-q:v",
            "2",
            pattern,
        ]
        try:
            completed = subprocess.run(
                args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=max(5, int(timeout_seconds or 120)),
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("FFmpeg trich toan bo frame qua thoi gian cho.") from exc
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr.strip() or "Trich toan bo frame that bai.")
        return [str(path) for path in sorted(Path(output_dir).glob("frame_*.jpg"))]

    def extract_frames_at_timestamps(
        self,
        input_path: str,
        output_dir: str,
        *,
        timestamps: list[float],
        fps: float,
        timeout_seconds: int = 120,
    ) -> list[str]:
        if not Path(input_path).exists():
            raise FileNotFoundError(f"Khong tim thay video: {input_path}")
        safe_fps = max(0.001, float(fps or 0.0))
        frame_numbers: list[int] = []
        seen: set[int] = set()
        for timestamp in timestamps:
            frame_number = max(0, int(round(max(0.0, float(timestamp)) * safe_fps)))
            if frame_number in seen:
                continue
            seen.add(frame_number)
            frame_numbers.append(frame_number)
        if not frame_numbers:
            return []
        Path(output_dir).mkdir(parents=True, exist_ok=True)
        pattern = str(Path(output_dir) / "frame_%05d.jpg")
        select_expr = "+".join(f"eq(n\\,{number})" for number in frame_numbers)
        args = [
            self.ffmpeg_path,
            "-y",
            "-nostdin",
            "-hide_banner",
            "-i",
            input_path,
            "-vf",
            f"select={select_expr}",
            "-vsync",
            "0",
            "-q:v",
            "2",
            pattern,
        ]
        try:
            completed = subprocess.run(
                args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=max(5, int(timeout_seconds or 120)),
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("FFmpeg trich frame theo timestamp qua thoi gian cho.") from exc
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr.strip() or "Trich frame theo timestamp that bai.")
        return [str(path) for path in sorted(Path(output_dir).glob("frame_*.jpg"))]
