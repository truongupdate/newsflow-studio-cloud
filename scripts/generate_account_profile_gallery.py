"""Render ten distinct per-account branding samples with resumable output."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.services.auto_publish.render_spec_builder import build_render_spec
from app_newsflow_legacy.services.render_backend import MoviePyRenderBackend
from app_newsflow_legacy.services.render_service import RenderService

OUT = ROOT / "output" / "account_profile_gallery"
IMAGES = [
    ROOT / "output" / "videos_style_v5" / "ffmpeg_assets" / "video_3" / f"scene_src_{i:02d}.jpg"
    for i in (1, 3, 5)
]
IMAGES = [p for p in IMAGES if p.is_file()] or [ROOT / "test_images" / f"test_{i}.jpg" for i in (1, 2, 3)]
LOGOS = sorted(Path(r"C:\Users\truon\Downloads\8_anh_avt_page").glob("*.png"))
COLORS = ["#008f5a", "#e91e63", "#1565c0", "#ef6c00", "#6a1b9a", "#00838f", "#c62828", "#2e7d32", "#ad1457", "#4527a0"]
NAMES = [
    "D\u00f2ng Tin M\u1edbi", "G\u00f3c Th\u1eddi S\u1ef1", "Nh\u1ecbp Tin Vi\u1ec7t", "Tin M\u1ed7i Ng\u00e0y",
    "Tin Nhanh 360", "Tin N\u00f3ng 24h", "To\u00e0n C\u1ea3nh 24", "\u0110i\u1ec3m Tin M\u1edbi", "News Xanh", "News \u0110\u1ecf",
]


def make_audio(path: Path, duration: float) -> None:
    completed = subprocess.run([
        r"C:\ffmpeg\bin\ffmpeg.exe", "-y", "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
        "-c:a", "aac", "-b:a", "96k", str(path),
    ], check=False, capture_output=True)
    if completed.returncode != 0 and (not path.exists() or path.stat().st_size < 100):
        raise RuntimeError(completed.stderr.decode("utf-8", "ignore"))


def make_custom_media(path: Path, color: str, duration: float) -> None:
    completed = subprocess.run([
        r"C:\ffmpeg\bin\ffmpeg.exe", "-y", "-f", "lavfi", "-i",
        f"color=c={color}:s=720x1280:r=12:d={duration}", "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path),
    ], check=False, capture_output=True)
    if completed.returncode != 0 and (not path.exists() or path.stat().st_size < 100):
        raise RuntimeError(completed.stderr.decode("utf-8", "ignore"))


async def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    duration = float(os.environ.get("GALLERY_DURATION", "6"))
    fps = int(os.environ.get("GALLERY_FPS", "20"))
    force = os.environ.get("GALLERY_FORCE", "0") == "1"
    start_index = max(1, int(os.environ.get("GALLERY_START", "1")))
    end_index = min(10, int(os.environ.get("GALLERY_END", "10")))
    audio = OUT / "voice.m4a"
    if force or not audio.exists():
        make_audio(audio, duration)
    intro = OUT / "custom_intro.mp4"
    outro = OUT / "custom_outro.mp4"
    if force or not intro.exists():
        make_custom_media(intro, "0x8f5a", 1.2)
    if force or not outro.exists():
        make_custom_media(outro, "0xe91e63", 1.0)
    service = RenderService(
        backend=MoviePyRenderBackend(
            ffmpeg=r"C:\ffmpeg\bin\ffmpeg.exe", ffprobe=r"C:\ffmpeg\bin\ffprobe.exe",
            preset="ultrafast", crf=32,
        ),
        output_dir=OUT,
    )
    rows: list[dict[str, object]] = []
    for index in range(start_index - 1, end_index):
        target = OUT / f"account_{index + 1:02d}.mp4"
        if not force and target.exists() and target.stat().st_size > 100_000:
            rows.append({"index": index + 1, "path": str(target), "status": "existing"})
            continue
        color = COLORS[index]
        logo = LOGOS[index % len(LOGOS)] if LOGOS else None
        profile = {
            "enabled": True,
            "channel_name": NAMES[index],
            "brand_label": NAMES[index].upper(),
            "primary_color": color,
            "banner_color": color,
            "subtitle_color": "#ffffff" if index % 2 else "#fff3cd",
            "font_size": 34 + (index % 4) * 4,
            "outline_enabled": index % 3 != 0,
            "shadow_enabled": index % 2 == 0,
            "opening_enabled": True,
            "opening_style": ["brand_bug", "compact_brand_strip", "news_graphic_package"][index % 3],
            "source_bar_enabled": index % 4 != 3,
            "source_bar_position": ["top_left", "top", "bottom"][index % 3],
            "date_badge_enabled": index % 2 == 0,
            "transition": ["fade", "slide", "none"][index % 3],
            "watermark_enabled": bool(logo),
            "watermark_path": str(logo) if logo else "",
            "intro_enabled": index in {7, 9},
            "intro_path": str(intro) if index in {7, 9} else "",
            "intro_duration": 1.2,
            "outro_enabled": index in {8, 9},
            "outro_path": str(outro) if index in {8, 9} else "",
            "outro_duration": 1.0,
        }
        if profile["intro_enabled"] is False:
            profile.pop("intro_path", None)
        if profile["outro_enabled"] is False:
            profile.pop("outro_path", None)
        # Keep every profile's chosen accent visible in the headline package;
        # the source images remain content-rich rather than color swatches.
        spec, resolution, warnings = build_render_spec(
            video_id=index + 1,
            images=IMAGES,
            script={
                "title": f"M\u1eabu video t\u00e0i kho\u1ea3n {index + 1}",
                "script": "Tin t\u1ee9c m\u1edbi nh\u1ea5t \u0111ang \u0111\u01b0\u1ee3c c\u1eadp nh\u1eadt. \u0110\u00e2y l\u00e0 video m\u1eabu theo th\u01b0\u01a1ng hi\u1ec7u ri\u00eang c\u1ee7a t\u00e0i kho\u1ea3n.",
            },
            voice_path=audio,
            voice_duration=duration,
            auto_publish_video={
                "_account_video_profile": profile,
                "style_preset": "newsflow_viral_news",
                "fps": fps,
                "render_quality": "draft",
                "crf": 32,
            },
            output_dir=OUT,
            source_name="NewsFlow",
        )
        result = await service.render(spec, resolution=resolution)
        result.output_path.replace(target)
        rows.append({
            "index": index + 1, "path": str(target), "status": "rendered", "profile": profile,
            "warnings": warnings, "resolution": resolution, "duration": duration, "fps": fps,
            "rendered_at": time.time(),
        })
        print(json.dumps({"index": index + 1, "path": str(target)}, ensure_ascii=False), flush=True)
    (OUT / f"report_{start_index:02d}_{end_index:02d}.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if start_index == 1 and end_index == 10:
        (OUT / "report.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"count": len(rows), "output": str(OUT), "report": str(OUT / "report.json")}, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
