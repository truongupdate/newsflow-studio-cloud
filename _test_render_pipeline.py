"""Quick test script to run auto-translate pipeline on a test video and capture logs."""
from __future__ import annotations

import json
import time
from pathlib import Path

from app.core.auto_translate.orchestrator import AutoTranslateVideoLoop

INPUT_VIDEO = r"C:\Users\truon\Downloads\videotesst\downloadvideoVN_-_has Logo.mp4"
OUTPUT_DIR = r"C:\Users\truon\.ai_video_factory_pro\test_render_benchmark"

logs: list[str] = []
timings: dict[str, float] = {}


def on_log(message: str) -> None:
    logs.append(message)
    print(message)


def main() -> None:
    start = time.perf_counter()
    loop = AutoTranslateVideoLoop(
        input_video=INPUT_VIDEO,
        output_dir=OUTPUT_DIR,
        max_rounds=1,
        auto_improve=False,
        config={
            "target_language": "vi",
            "tts_speed_min": 1.05,
            "tts_speed_max": 1.18,
            "ocr_max_frames": 32,
            "ocr_sample_interval": 0.5,
            "bbox_padding": 16,
            "blur_strength": 22,
            "text_remove_mode": "blur",
            "render_crf": 22,
            "audio_mode": "ducking_mix",
            "avoid_intermediate_render": True,
            "ocr_fast_visual_detector": True,
            "reuse_ocr_regions": False,
            "tts_reuse_cache": False,
            "translation_reuse_cache": False,
            "reuse_asr_transcript_cache": True,
            "post_render_ocr_eval": False,
            "render_preset": "fast",
        },
        ffmpeg_path="ffmpeg",
        ffprobe_path="ffprobe",
        on_log=on_log,
    )

    try:
        result = loop.run()
        elapsed = time.perf_counter() - start
        print(f"\n{'='*60}")
        print(f"RESULT: passed={result.passed}, score={result.best_score:.4f}")
        print(f"Final video: {result.final_video}")
        print(f"Total time: {elapsed:.1f}s")
        print(f"Remaining issues: {result.remaining_issues}")
        print(f"Report: {result.report_json}")

        # Write timing summary
        summary_path = Path(OUTPUT_DIR) / "benchmark_summary.json"
        summary_path.write_text(
            json.dumps(
                {
                    "total_seconds": round(elapsed, 2),
                    "passed": result.passed,
                    "best_score": round(result.best_score, 4),
                    "remaining_issues": result.remaining_issues,
                    "final_video": result.final_video,
                    "log_count": len(logs),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    except Exception as exc:
        elapsed = time.perf_counter() - start
        print(f"\nERROR after {elapsed:.1f}s: {exc}")
        import traceback
        traceback.print_exc()

    # Save full logs
    log_path = Path(OUTPUT_DIR) / "benchmark_logs.txt"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("\n".join(logs), encoding="utf-8")
    print(f"\nLogs saved: {log_path}")


if __name__ == "__main__":
    main()
