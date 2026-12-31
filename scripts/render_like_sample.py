from __future__ import annotations

import argparse
import json
import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

DEFAULT_WIDTH = 1080
DEFAULT_HEIGHT = 1920
DEFAULT_FPS = 30.0


@dataclass(slots=True)
class VideoInfo:
    path: Path
    width: int
    height: int
    duration: float
    fps: float
    has_audio: bool


@dataclass(slots=True)
class CropBox:
    x: int
    y: int
    width: int
    height: int
    confidence: float


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Render video theo style dọc giống video mẫu: 9:16, crop thông minh, logo góc phải và phụ đề hộp trắng."
    )
    parser.add_argument("--sample", default="", help="Video mẫu để lấy kích thước/FPS. Nếu bỏ trống dùng 1080x1920@30.")
    parser.add_argument("--input", required=True, help="Video nguồn cần render.")
    parser.add_argument("--output", required=True, help="File MP4 đầu ra.")
    parser.add_argument(
        "--layout",
        choices=("smart-crop", "fit-on-blur"),
        default="smart-crop",
        help="smart-crop giống video mẫu nhất; fit-on-blur giữ đủ khung ngang hơn.",
    )
    parser.add_argument("--subtitle", default="", help="SRT/ASS phụ đề rời để burn theo style hộp trắng của mẫu.")
    parser.add_argument("--preview-seconds", type=float, default=0.0, help="Render thử N giây đầu, 0 là render toàn bộ.")
    parser.add_argument("--watermark-text", default="RP", help="Chữ trong logo tròn góc phải. Để rỗng để tắt logo.")
    parser.add_argument("--watermark-image", default="", help="PNG watermark riêng, ưu tiên hơn watermark-text.")
    parser.add_argument("--crf", type=int, default=20, help="CRF x264, thấp hơn là nét hơn.")
    parser.add_argument("--preset", default="veryfast", help="Preset encoder x264.")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    args = parser.parse_args()

    ffmpeg = require_binary(args.ffmpeg)
    ffprobe = require_binary(args.ffprobe)
    source = probe_video(Path(args.input), ffprobe)
    target = probe_video(Path(args.sample), ffprobe) if args.sample else None
    target_width, target_height, target_fps = target_style(source, target)

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    work_dir = output.parent / f"{output.stem}.assets"
    work_dir.mkdir(parents=True, exist_ok=True)

    watermark_path: Path | None = Path(args.watermark_image) if args.watermark_image else None
    if args.watermark_text.strip() and watermark_path is None:
        watermark_path = work_dir / "sample_style_logo.png"
        create_round_logo(watermark_path, args.watermark_text.strip())

    crop = analyze_crop(source, target_width, target_height) if args.layout == "smart-crop" else None
    command = build_ffmpeg_command(
        ffmpeg=ffmpeg,
        source=source,
        output=output,
        target_width=target_width,
        target_height=target_height,
        target_fps=target_fps,
        layout=args.layout,
        crop=crop,
        watermark_path=watermark_path if watermark_path is not None and watermark_path.exists() else None,
        subtitle_path=Path(args.subtitle) if args.subtitle else None,
        preview_seconds=max(0.0, args.preview_seconds),
        crf=max(0, min(51, args.crf)),
        preset=args.preset,
    )
    print("FFmpeg:")
    print(subprocess.list2cmdline(command))
    subprocess.run(command, check=True)

    summary = {
        "input": str(source.path),
        "output": str(output),
        "target": f"{target_width}x{target_height}@{target_fps:g}",
        "layout": args.layout,
        "crop": asdict(crop) if crop else None,
        "watermark": str(watermark_path) if watermark_path is not None else "",
    }
    (work_dir / "render_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Done: {output}")
    return 0


def require_binary(name: str) -> str:
    if Path(name).exists():
        return str(Path(name))
    found = shutil.which(name)
    if not found:
        raise FileNotFoundError(f"Không tìm thấy binary: {name}")
    return found


def probe_video(path: Path, ffprobe: str) -> VideoInfo:
    if not path.exists():
        raise FileNotFoundError(f"Không tìm thấy video: {path}")
    command = [
        ffprobe,
        "-v",
        "error",
        "-show_format",
        "-show_streams",
        "-of",
        "json",
        str(path),
    ]
    completed = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", check=False)
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr.strip() or f"ffprobe lỗi với {path}")
    data = json.loads(completed.stdout or "{}")
    video = next((stream for stream in data.get("streams", []) if stream.get("codec_type") == "video"), None)
    audio = next((stream for stream in data.get("streams", []) if stream.get("codec_type") == "audio"), None)
    if not video:
        raise RuntimeError(f"File không có stream video: {path}")
    return VideoInfo(
        path=path,
        width=int(video.get("width") or 0),
        height=int(video.get("height") or 0),
        duration=float((data.get("format") or {}).get("duration") or video.get("duration") or 0.0),
        fps=parse_fps(video.get("avg_frame_rate") or video.get("r_frame_rate")) or DEFAULT_FPS,
        has_audio=bool(audio),
    )


def parse_fps(value: object) -> float | None:
    text = str(value or "")
    if not text or text == "0/0":
        return None
    if "/" in text:
        left, right = text.split("/", 1)
        denominator = float(right or 0)
        if denominator <= 0:
            return None
        return round(float(left or 0) / denominator, 3)
    return float(text)


def target_style(source: VideoInfo, sample: VideoInfo | None) -> tuple[int, int, float]:
    if sample and sample.width > 0 and sample.height > 0:
        width = make_even(sample.width)
        height = make_even(sample.height)
        fps = sample.fps or DEFAULT_FPS
    else:
        width, height, fps = DEFAULT_WIDTH, DEFAULT_HEIGHT, DEFAULT_FPS
    if width < height:
        return width, height, fps
    # Người dùng đưa nhầm sample ngang thì vẫn xuất Reels 9:16.
    height = max(height, DEFAULT_HEIGHT)
    width = make_even(round(height * 9 / 16))
    return width, make_even(height), fps


def analyze_crop(info: VideoInfo, target_width: int, target_height: int) -> CropBox:
    target_ratio = target_width / target_height
    source_ratio = info.width / info.height
    if source_ratio >= target_ratio:
        crop_h = info.height
        crop_w = make_even(min(info.width, round(crop_h * target_ratio)))
    else:
        crop_w = info.width
        crop_h = make_even(min(info.height, round(crop_w / target_ratio)))

    center_x, center_y, confidence = detect_subject_center(info)
    x = clamp(round(center_x - crop_w / 2), 0, max(0, info.width - crop_w))
    y = clamp(round(center_y - crop_h / 2), 0, max(0, info.height - crop_h))
    return CropBox(make_even(x), make_even(y), make_even(crop_w), make_even(crop_h), round(confidence, 3))


def detect_subject_center(info: VideoInfo) -> tuple[float, float, float]:
    try:
        import cv2
        import numpy as np
    except Exception:
        return info.width / 2, info.height / 2, 0.0

    capture = cv2.VideoCapture(str(info.path))
    if not capture.isOpened():
        return info.width / 2, info.height / 2, 0.0

    face_cascade = cv2.CascadeClassifier(str(Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"))
    centers: list[tuple[float, float, float]] = []
    frame_count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    fps = float(capture.get(cv2.CAP_PROP_FPS) or info.fps or DEFAULT_FPS)
    duration = info.duration or (frame_count / fps if fps > 0 else 0)
    sample_times = [duration * value for value in (0.10, 0.22, 0.34, 0.46, 0.58, 0.70, 0.82, 0.92)]

    for seconds in sample_times:
        capture.set(cv2.CAP_PROP_POS_MSEC, max(0.0, seconds) * 1000)
        ok, frame = capture.read()
        if not ok or frame is None:
            continue
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        small = cv2.resize(gray, (max(1, gray.shape[1] // 2), max(1, gray.shape[0] // 2)))
        faces = face_cascade.detectMultiScale(small, scaleFactor=1.1, minNeighbors=4, minSize=(24, 24))
        for x, y, w, h in faces:
            centers.append(((x + w / 2) * 2, (y + h / 2) * 2, float(w * h) * 5.0))
        if len(faces):
            continue

        # Fallback: lấy tâm vùng có nhiều cạnh/chi tiết nhất. Cách này ổn cho cảnh POV/đối thoại khi không thấy mặt rõ.
        resized = cv2.resize(gray, (160, max(1, round(160 * gray.shape[0] / gray.shape[1]))))
        edges = cv2.Canny(resized, 60, 160).astype("float32")
        col_weight = edges.sum(axis=0)
        row_weight = edges.sum(axis=1)
        if float(col_weight.sum()) <= 0 or float(row_weight.sum()) <= 0:
            continue
        xs = np.arange(edges.shape[1], dtype="float32")
        ys = np.arange(edges.shape[0], dtype="float32")
        cx = float((xs * col_weight).sum() / col_weight.sum()) * (info.width / edges.shape[1])
        cy = float((ys * row_weight).sum() / row_weight.sum()) * (info.height / edges.shape[0])
        centers.append((cx, cy, float(col_weight.sum()) / 100.0))

    capture.release()
    if not centers:
        return info.width / 2, info.height / 2, 0.0
    total = sum(max(weight, 1.0) for _, _, weight in centers)
    center_x = sum(x * max(weight, 1.0) for x, _, weight in centers) / total
    center_y = sum(y * max(weight, 1.0) for _, y, weight in centers) / total
    confidence = min(1.0, total / max(1.0, info.width * info.height * 0.04))
    return center_x, center_y, confidence


def build_ffmpeg_command(
    *,
    ffmpeg: str,
    source: VideoInfo,
    output: Path,
    target_width: int,
    target_height: int,
    target_fps: float,
    layout: str,
    crop: CropBox | None,
    watermark_path: Path | None,
    subtitle_path: Path | None,
    preview_seconds: float,
    crf: int,
    preset: str,
) -> list[str]:
    command = [ffmpeg, "-y", "-hide_banner", "-i", str(source.path)]
    watermark_index = None
    if watermark_path:
        watermark_index = 1
        command.extend(["-loop", "1", "-i", str(watermark_path)])

    filter_parts: list[str] = []
    if layout == "fit-on-blur":
        filter_parts.append(
            f"[0:v]split=2[bg][fg];"
            f"[bg]scale={target_width}:{target_height}:force_original_aspect_ratio=increase,"
            f"crop={target_width}:{target_height},boxblur=32:1,eq=saturation=1.08:contrast=1.05[bgv];"
            f"[fg]scale={target_width}:{target_height}:force_original_aspect_ratio=decrease,unsharp=3:3:0.45[fgv];"
            f"[bgv][fgv]overlay=(W-w)/2:(H-h)/2[vbase]"
        )
    else:
        if crop is None:
            crop = CropBox(0, 0, source.width, source.height, 0.0)
        filter_parts.append(
            f"[0:v]crop={crop.width}:{crop.height}:{crop.x}:{crop.y},"
            f"scale={target_width}:{target_height}:force_original_aspect_ratio=increase,"
            f"crop={target_width}:{target_height},setsar=1,eq=saturation=1.05:contrast=1.035,unsharp=3:3:0.45[vbase]"
        )

    current = "[vbase]"
    if watermark_index is not None:
        margin_x = round(target_width * 0.032)
        margin_y = round(target_height * 0.012)
        logo_size = make_even(round(target_width * 0.085))
        filter_parts.append(
            f"[{watermark_index}:v]scale={logo_size}:{logo_size}[logo];"
            f"{current}[logo]overlay=W-w-{margin_x}:{margin_y}:format=auto[vwm]"
        )
        current = "[vwm]"
    if subtitle_path:
        style = subtitle_force_style(target_height)
        filter_parts.append(f"{current}subtitles='{escape_filter_path(str(subtitle_path))}':force_style='{style}'[vsub]")
        current = "[vsub]"
    filter_parts.append(f"{current}fps={target_fps:g},setsar=1,format=yuv420p[vout]")

    command.extend(["-filter_complex", ";".join(filter_parts), "-map", "[vout]"])
    if source.has_audio:
        command.extend(["-map", "0:a:0?", "-c:a", "aac", "-b:a", "192k"])
    else:
        command.append("-an")
    if preview_seconds > 0:
        command.extend(["-t", f"{preview_seconds:.3f}"])
    command.extend(
        [
            "-c:v",
            "libx264",
            "-preset",
            preset,
            "-crf",
            str(crf),
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            "-shortest",
            str(output),
        ]
    )
    return command


def create_round_logo(path: Path, text: str) -> None:
    from PIL import Image, ImageDraw

    size = 256
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse((8, 8, size - 8, size - 8), fill=(168, 6, 22, 235), outline=(245, 215, 132, 255), width=8)
    draw.ellipse((24, 24, size - 24, size - 24), outline=(255, 255, 255, 180), width=3)
    font = load_font(size=76)
    small_font = load_font(size=28)
    label = text[:6].upper()
    bbox = draw.textbbox((0, 0), label, font=font)
    draw.text(((size - (bbox[2] - bbox[0])) / 2, 78), label, fill=(255, 255, 255, 255), font=font)
    sub = "REVIEW"
    sub_box = draw.textbbox((0, 0), sub, font=small_font)
    draw.text(((size - (sub_box[2] - sub_box[0])) / 2, 156), sub, fill=(255, 245, 220, 255), font=small_font)
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path)


def load_font(size: int):
    from PIL import ImageFont

    for candidate in (
        Path("C:/Windows/Fonts/arialbd.ttf"),
        Path("C:/Windows/Fonts/Arial.ttf"),
        Path("C:/Windows/Fonts/segoeuib.ttf"),
    ):
        if candidate.exists():
            return ImageFont.truetype(str(candidate), size)
    return ImageFont.load_default()


def subtitle_force_style(target_height: int) -> str:
    fontsize = max(36, round(target_height * 0.034))
    margin_v = max(180, round(target_height * 0.155))
    return (
        "Fontname=Arial,"
        f"Fontsize={fontsize},"
        "PrimaryColour=&H000000&,"
        "BackColour=&H00FFFFFF&,"
        "OutlineColour=&H00FFFFFF&,"
        "BorderStyle=3,"
        "Outline=10,"
        "Shadow=1,"
        "Bold=1,"
        "Alignment=2,"
        f"MarginV={margin_v}"
    )


def escape_filter_path(path: str) -> str:
    escaped = path.replace("\\", "/")
    for raw, replacement in ((":", "\\:"), ("'", "\\'"), (",", "\\,"), (";", "\\;"), ("[", "\\["), ("]", "\\]")):
        escaped = escaped.replace(raw, replacement)
    return escaped


def make_even(value: int) -> int:
    if value <= 0:
        return 0
    return value if value % 2 == 0 else value - 1


def clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


if __name__ == "__main__":
    raise SystemExit(main())
