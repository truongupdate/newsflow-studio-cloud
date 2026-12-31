from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.optimization_loop import OptimizationLoopRunner


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run continuous QA/performance optimization checks.")
    parser.add_argument("--profile", choices=("quick", "standard", "full"), default="quick")
    parser.add_argument("--artifact-root", default=str(ROOT / "artifacts" / "optimization"))
    parser.add_argument("--json", action="store_true", help="Print full report JSON instead of a short summary.")
    args = parser.parse_args(argv)

    runner = OptimizationLoopRunner(repo_root=ROOT, artifact_root=args.artifact_root)
    report = runner.run(profile=args.profile)
    payload = report.to_dict()
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(
            json.dumps(
                {
                    "run_id": report.run_id,
                    "profile": report.profile,
                    "overall": round(report.scorecard.overall, 2),
                    "accuracy": round(report.scorecard.accuracy, 2),
                    "speed": round(report.scorecard.speed, 2),
                    "promoted": report.promoted,
                    "rollback_required": report.comparison.rollback_required,
                    "report_json": str(Path(report.run_dir) / "report.json"),
                    "report_md": str(Path(report.run_dir) / "report.md"),
                    "recommendations": report.recommendations,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    return 0 if not report.comparison.rollback_required else 2


if __name__ == "__main__":
    raise SystemExit(main())
