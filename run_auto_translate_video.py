from __future__ import annotations

import argparse
import sys
from pathlib import Path

from app.core.auto_translate_video import AutoTranslateVideoLoop, load_or_create_config


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Auto translate/dub/subtitle video with iterative evaluation.")
    parser.add_argument("--input", required=True, help="Input video path")
    parser.add_argument("--output", required=True, help="Output directory")
    parser.add_argument("--auto-improve", action="store_true", help="Run iterative auto-improvement rounds")
    parser.add_argument("--max-rounds", type=int, default=None, help="Maximum render/evaluation rounds")
    parser.add_argument("--ffmpeg", default="ffmpeg", help="FFmpeg binary path")
    parser.add_argument("--ffprobe", default="ffprobe", help="FFprobe binary path")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    output_dir = Path(args.output)
    config = load_or_create_config(output_dir)
    loop = AutoTranslateVideoLoop(
        input_video=args.input,
        output_dir=output_dir,
        max_rounds=args.max_rounds,
        auto_improve=bool(args.auto_improve),
        config=config,
        ffmpeg_path=args.ffmpeg,
        ffprobe_path=args.ffprobe,
    )
    try:
        result = loop.run()
    except Exception as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        print(f"Log: {output_dir / 'logs' / 'auto_process.log'}", file=sys.stderr)
        return 1

    print(f"Final video: {result.final_video}")
    print(f"Best round video: {result.best_video}")
    print(f"Overall score: {result.best_score:.4f}")
    print(f"Rounds run: {result.rounds_run}")
    print("Fixed issues: " + (", ".join(result.fixed_issues) if result.fixed_issues else "none"))
    print("Remaining issues: " + (", ".join(result.remaining_issues) if result.remaining_issues else "none"))
    print(f"Report JSON: {result.report_json}")
    print(f"Report TXT: {result.report_txt}")
    if not result.passed:
        print("WARNING: Best video was saved, but it did not meet every production threshold.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
