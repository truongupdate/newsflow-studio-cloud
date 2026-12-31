"""Probe and visually compare the ten account-branding gallery videos."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from PIL import Image, ImageStat

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "output" / "account_profile_gallery"
FFPROBE = r"C:\ffmpeg\bin\ffprobe.exe"
FFMPEG = r"C:\ffmpeg\bin\ffmpeg.exe"
COLORS = ["#008f5a", "#e91e63", "#1565c0", "#ef6c00", "#6a1b9a", "#00838f", "#c62828", "#2e7d32", "#ad1457", "#4527a0"]
NAMES = [
    "D\u00f2ng Tin M\u1edbi", "G\u00f3c Th\u1eddi S\u1ef1", "Nh\u1ecbp Tin Vi\u1ec7t", "Tin M\u1ed7i Ng\u00e0y",
    "Tin Nhanh 360", "Tin N\u00f3ng 24h", "To\u00e0n C\u1ea3nh 24", "\u0110i\u1ec3m Tin M\u1edbi", "News Xanh", "News \u0110\u1ecf",
]


def probe(path: Path) -> dict:
    raw = subprocess.check_output([
        FFPROBE, "-v", "error", "-show_entries", "format=duration:stream=codec_name,codec_type,width,height,avg_frame_rate",
        "-of", "json", str(path),
    ])
    return json.loads(raw.decode("utf-8"))


def grab(path: Path, out: Path, timestamp: float) -> None:
    subprocess.run([FFMPEG, "-y", "-ss", str(timestamp), "-i", str(path), "-frames:v", "1", "-q:v", "2", str(out)], check=True, capture_output=True)


def rgb(hex_color: str) -> tuple[int, int, int]:
    return tuple(int(hex_color[i:i + 2], 16) for i in (1, 3, 5))


def perceptual_fingerprint(image: Image.Image) -> str:
    small = image.convert("L").resize((16, 16))
    pixels = list(small.getdata())
    average = sum(pixels) / len(pixels)
    return "".join("1" if pixel >= average else "0" for pixel in pixels)


def hamming(left: str, right: str) -> int:
    return sum(a != b for a, b in zip(left, right))


def main() -> None:
    thumbs = OUT / "thumbnails"
    thumbs.mkdir(exist_ok=True)
    rows = []
    images: list[Image.Image] = []
    fingerprints: list[str] = []
    for index in range(1, 11):
        video = OUT / f"account_{index:02d}.mp4"
        metadata = probe(video)
        streams = metadata.get("streams", [])
        video_stream = next((s for s in streams if s.get("codec_type") == "video"), {})
        audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), {})
        duration = float(metadata.get("format", {}).get("duration", 0.0) or 0.0)
        sample_paths = []
        for marker, timestamp in (("start", 0.2), ("middle", max(0.2, duration / 2)), ("end", max(0.2, duration - 0.2))):
            thumb = thumbs / f"account_{index:02d}_{marker}.jpg"
            grab(video, thumb, timestamp)
            sample_paths.append(str(thumb))
        first = Image.open(sample_paths[0]).convert("RGB")
        images.append(first.resize((180, 320)))
        sample_fingerprints = [perceptual_fingerprint(Image.open(path).convert("RGB")) for path in sample_paths]
        fingerprint = "".join(sample_fingerprints)
        fingerprints.append(fingerprint)
        stat = ImageStat.Stat(first)
        expected = rgb(COLORS[index - 1])
        mean = tuple(round(v, 1) for v in stat.mean)
        color_distance = round(sum((mean[i] - expected[i]) ** 2 for i in range(3)) ** 0.5, 1)
        rows.append({
            "index": index, "video": str(video), "channel_name": NAMES[index - 1],
            "duration": duration, "width": video_stream.get("width"), "height": video_stream.get("height"),
            "video_codec": video_stream.get("codec_name"), "audio_codec": audio_stream.get("codec_name"),
            "has_audio": bool(audio_stream), "expected_primary_color": COLORS[index - 1],
            "thumbnail_mean_rgb": mean, "primary_color_distance": color_distance,
            "thumbnail_fingerprint": fingerprint,
            "thumbnails": sample_paths,
        })
    sheet = Image.new("RGB", (5 * 180, 2 * 320), "#10131c")
    for index, image in enumerate(images):
        sheet.paste(image, ((index % 5) * 180, (index // 5) * 320))
    sheet_path = OUT / "contact_sheet.jpg"
    sheet.save(sheet_path, quality=90)
    valid = [r for r in rows if r["video_codec"] == "h264" and r["audio_codec"] == "aac" and r["width"] == 720 and r["height"] == 1280 and r["has_audio"] and 5.0 <= r["duration"] <= 9.0]
    pairwise_distances = [hamming(fingerprints[i], fingerprints[j]) for i in range(len(fingerprints)) for j in range(i + 1, len(fingerprints))]
    report = {"videos": rows, "valid_count": len(valid), "unique_thumbnail_fingerprints": len(set(fingerprints)), "minimum_pairwise_hamming": min(pairwise_distances) if pairwise_distances else 0, "average_pairwise_hamming": round(sum(pairwise_distances) / len(pairwise_distances), 1) if pairwise_distances else 0, "contact_sheet": str(sheet_path), "quality_notes": [
        "All samples are vertical H.264/AAC MP4 with audio." if len(valid) == 10 else f"Only {len(valid)}/10 samples passed technical validation.",
        "Profiles intentionally vary channel name, logo, primary/subtitle colors, opening style, typography, source-bar position, date badge, and transition.",
        "Thumbnail fingerprints are compared pairwise to catch accidental duplicate layouts.",
        "Intro/outro paths are enabled in samples 8-10 and their extra duration is expected; inspect their start/end thumbnails for the custom media colors.",
    ]}
    (OUT / "evaluation.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"valid_count": len(valid), "evaluation": str(OUT / "evaluation.json"), "contact_sheet": str(sheet_path)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
