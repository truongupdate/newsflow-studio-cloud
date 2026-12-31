"""Quick render benchmark: renders a 30s test video and logs timing per step.

Usage:
    python scripts/bench_render.py [--images DIR] [--voice PATH] [--out DIR]
                                   [--output-path PATH] [--duration SECONDS]
                                   [--resolution WxH]

If --images is provided, uses real images from that directory.
If --voice is provided, uses that audio file for narration timing.
Otherwise generates a minimal test with solid-color backgrounds.

Example with your images:
    python scripts/bench_render.py --images "C:/Users/truon/Downloads/videotintuc" --out output/bench
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def _find_images(directory: Path, max_count: int = 8) -> list[str]:
    """Find image files in a directory."""
    extensions = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
    images = []
    for f in sorted(directory.iterdir()):
        if f.suffix.lower() in extensions and f.is_file():
            images.append(str(f))
            if len(images) >= max_count:
                break
    return images


def _generate_test_images(output_dir: Path, count: int = 6) -> list[str]:
    """Generate solid-color test images for benchmarking."""
    import numpy as np
    from PIL import Image

    output_dir.mkdir(parents=True, exist_ok=True)
    colors = [
        (30, 60, 120), (120, 30, 60), (60, 120, 30),
        (100, 50, 150), (150, 100, 50), (50, 150, 100),
        (80, 80, 160), (160, 80, 80),
    ]
    paths = []
    for i in range(min(count, len(colors))):
        arr = np.full((1920, 1080, 3), colors[i], dtype=np.uint8)
        # Add some visual interest
        arr[400:500, :, :] = 255
        path = output_dir / f"test_bg_{i}.png"
        Image.fromarray(arr).save(path)
        paths.append(str(path))
    return paths


def main() -> int:
    parser = argparse.ArgumentParser(description="Render benchmark")
    parser.add_argument("--images", type=str, help="Directory with source images")
    parser.add_argument("--voice", type=str, help="Voice audio file path")
    parser.add_argument("--out", type=str, default="output/bench", help="Output directory")
    parser.add_argument("--output-path", type=str, help="Exact MP4 output path")
    parser.add_argument("--duration", type=float, default=30.0, help="Target duration in seconds")
    parser.add_argument("--resolution", type=str, default="720x1280", help="Output resolution, e.g. 720x1280")
    args = parser.parse_args()

    output_dir = Path(args.out)
    output_dir.mkdir(parents=True, exist_ok=True)

    print("=" * 60)
    print("NEWSFLOW RENDER BENCHMARK")
    print("=" * 60)

    # Step 1: Prepare visuals
    t0 = time.perf_counter()
    if args.images:
        img_dir = Path(args.images)
        if not img_dir.is_dir():
            print(f"ERROR: --images directory not found: {img_dir}")
            return 1
        visuals = _find_images(img_dir)
        print(f"[VISUALS] Found {len(visuals)} images in {img_dir}")
    else:
        test_img_dir = output_dir / "_test_images"
        visuals = _generate_test_images(test_img_dir)
        print(f"[VISUALS] Generated {len(visuals)} test images")

    if not visuals:
        print("ERROR: No images found. Provide --images or let script generate them.")
        return 1

    t_visuals = time.perf_counter() - t0
    print(f"[VISUALS] Prepared in {t_visuals:.2f}s")

    # Step 2: Build render spec
    t1 = time.perf_counter()
    from app_newsflow_legacy.services.render_service import (
        CompositionPlan,
        RenderTemplate,
        SubtitleCue,
        build_subtitles,
        build_word_windows,
        normalize_headline,
    )
    from app_newsflow_legacy.services.render_backend import (
        MoviePyRenderBackend,
        describe_clip_build,
    )
    from app_newsflow_legacy.services.video_pipeline_service import DEFAULT_OVERLAY_OPTIONS

    # Simulate a social-native Vietnamese short-news narration.
    narration = (
        "Một vụ việc gây chú ý vừa được ghi nhận trong ngày hôm nay. "
        "Điểm đáng nói là các chi tiết ban đầu đang khiến nhiều người đặt câu hỏi. "
        "Cơ quan chức năng cho biết những thông tin chính sẽ tiếp tục được xác minh. "
        "Những người liên quan được khuyến cáo theo dõi thông báo chính thức. "
        "Bạn nghĩ chi tiết nào trong vụ việc này cần được làm rõ trước tiên?"
    )
    voice_duration = max(1.0, float(args.duration))
    headline = normalize_headline("Vụ việc trong ngày gây chú ý")

    subtitles = build_subtitles(narration, voice_duration)
    word_windows = build_word_windows(subtitles)

    opts = dict(DEFAULT_OVERLAY_OPTIONS)
    plan = CompositionPlan(
        template=RenderTemplate.TIKTOK_NEWS,
        resolution=str(args.resolution),
        layers=["background", "subtitles"],
        subtitles=subtitles,
        ken_burns=bool(opts.get("image_motion_enabled", False)),
        watermark=False,
        lower_third="NEWSFLOW - 08/06/2026",
        audio_tracks=[args.voice] if args.voice else [],
        visuals=visuals,
        headline=headline,
        headline_card=bool(opts.get("headline_card", True)),
        news_banner=bool(opts.get("news_banner", False)),
        branded_overlay_enabled=bool(opts.get("branded_overlay_enabled", True)),
        branded_overlay_style=str(opts.get("branded_overlay_style", "brand_bug")),
        branded_overlay_label=str(opts.get("branded_overlay_label", "NEWSFLOW")),
        branded_overlay_color=str(opts.get("branded_overlay_color", "#e91e63")),
        karaoke_captions=bool(opts.get("karaoke_captions", False)),
        subtitle_style=str(opts.get("subtitle_style", "classic")),
        subtitle_font_size=int(opts.get("subtitle_font_size", 50)),
        subtitle_stroke=bool(opts.get("subtitle_stroke", True)),
        subtitle_stroke_width=int(opts.get("subtitle_stroke_width", 4)),
        subtitle_shadow=bool(opts.get("subtitle_shadow", True)),
        subtitle_box=bool(opts.get("subtitle_box", False)),
        subtitle_position=str(opts.get("subtitle_position", "lower_safe")),
        subtitle_max_lines=int(opts.get("subtitle_max_lines", 2)),
        subtitle_highlight_color=str(opts.get("subtitle_highlight_color", "#e91e63")),
        subtitles_enabled=bool(opts.get("subtitles_enabled", True)),
        progress_bar=bool(opts.get("progress_bar", False)),
        source_bar_enabled=bool(opts.get("source_bar_enabled", True)),
        source_bar_position=str(opts.get("source_bar_position", "top_left")),
        source_bar_opacity=float(opts.get("source_bar_opacity", 0.0)),
        source_bar_font_size=int(opts.get("source_bar_font_size", 13)),
        image_fit_mode=str(opts.get("image_fit_mode", "cover_crop")),
        blur_background=bool(opts.get("blur_background", False)),
        image_motion_enabled=bool(opts.get("image_motion_enabled", False)),
        image_motion_style=str(opts.get("image_motion_style", "zoom_slide")),
        zoom_intensity=str(opts.get("zoom_intensity", "strong")),
        scene_cut_seconds=float(opts.get("scene_cut_seconds", 3.5)),
        render_crf=int(opts.get("render_crf", 26)),
        render_bitrate=str(opts.get("render_bitrate", "4M")),
        ffmpeg_preset=str(opts.get("ffmpeg_preset", "ultrafast")),
        fps=int(opts.get("fps", 24)),
        word_windows=word_windows if bool(opts.get("karaoke_captions")) else [],
    )

    spec = describe_clip_build(plan, background=None, watermark_path=None)
    t_plan = time.perf_counter() - t1
    print(f"\n[PLAN] Built composition plan in {t_plan:.2f}s")
    print(f"  Resolution: {spec.width}x{spec.height}")
    print(f"  Duration: {spec.duration:.1f}s")
    print(f"  FPS: {spec.fps}")
    print(f"  Subtitles: {spec.subtitle_count} cues")
    print(f"  Visuals: {len(spec.visuals)}")
    print(f"  Karaoke: {spec.karaoke_captions}")
    print(f"  Blur fill: {spec.blur_background}")
    print(f"  CRF: {spec.render_crf}, Bitrate: {spec.render_bitrate}")
    print(f"  FFmpeg preset: {spec.ffmpeg_preset}")

    # Step 3: Encode
    print(f"\n[ENCODE] Starting MoviePy encode...")
    t2 = time.perf_counter()

    import asyncio

    backend = MoviePyRenderBackend(fps=spec.fps, preset=spec.ffmpeg_preset, crf=spec.render_crf)
    output_path = Path(args.output_path) if args.output_path else output_dir / "bench_video_720x1280.mp4"
    output_path.parent.mkdir(parents=True, exist_ok=True)

    async def _encode():
        return await backend.encode(plan, output_path)

    duration = asyncio.run(_encode())
    t_encode = time.perf_counter() - t2

    print(f"[ENCODE] Complete in {t_encode:.1f}s")
    print(f"  Output: {output_path}")
    print(f"  Duration: {duration:.1f}s")
    print(f"  File size: {output_path.stat().st_size / 1024 / 1024:.1f} MB")
    print(f"  Realtime ratio: {t_encode / duration:.1f}x (lower is better)")

    # Summary
    total = time.perf_counter() - t0
    print(f"\n{'=' * 60}")
    print(f"TOTAL: {total:.1f}s for {duration:.1f}s video ({total/duration:.1f}x realtime)")
    print(f"  Visuals: {t_visuals:.2f}s")
    print(f"  Planning: {t_plan:.2f}s")
    print(f"  Encoding: {t_encode:.1f}s ({t_encode/total*100:.0f}% of total)")
    print(f"{'=' * 60}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
