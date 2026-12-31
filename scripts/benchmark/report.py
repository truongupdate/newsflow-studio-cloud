"""Aggregate checkpoint records into rankings + a Markdown report.

File: scripts/benchmark/report.py
Purpose: Read all per-(model, duration) results from the checkpoint and produce
    the final deliverables: an overall leaderboard (avg total score, speed,
    token cost) and the category winners (Best Overall, Best Quality, Best
    Speed, Best Cost, Best Long-form Reasoning, Best News Video Generation,
    Best Viral Content Generation). Emits both a machine-readable JSON summary
    and a human-readable Markdown report.
Author: NewsFlow AI Team
Date: 2026-06-02
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class ModelAgg:
    """Aggregated metrics for one model across all durations."""

    model: str
    runs: int = 0
    ok_runs: int = 0
    total_score_sum: float = 0.0
    latency_sum: float = 0.0
    tokens_sum: int = 0
    # Per-criterion sums (over ok runs).
    crit_sums: dict = field(default_factory=lambda: defaultdict(float))
    # Per-duration total score (for long-form analysis).
    per_duration: dict = field(default_factory=lambda: defaultdict(list))

    @property
    def avg_score(self) -> float:
        return round(self.total_score_sum / self.ok_runs, 2) if self.ok_runs else 0.0

    @property
    def avg_latency(self) -> float:
        return round(self.latency_sum / self.ok_runs, 2) if self.ok_runs else 0.0

    @property
    def avg_tokens(self) -> int:
        return round(self.tokens_sum / self.ok_runs) if self.ok_runs else 0

    def crit_avg(self, name: str) -> float:
        return round(self.crit_sums[name] / self.ok_runs, 2) if self.ok_runs else 0.0

    def duration_avg(self, duration: int) -> float:
        vals = self.per_duration.get(duration, [])
        return round(sum(vals) / len(vals), 2) if vals else 0.0


_CRITERIA = (
    "content_accuracy", "hook_quality", "voiceover_naturalness",
    "virality", "ready_to_use",
)


def aggregate(records: list[dict]) -> dict[str, ModelAgg]:
    """Fold raw records into per-model aggregates."""
    aggs: dict[str, ModelAgg] = {}
    for rec in records:
        model = rec["model"]
        agg = aggs.setdefault(model, ModelAgg(model=model))
        agg.runs += 1
        if not rec.get("ok"):
            continue
        agg.ok_runs += 1
        scores = rec.get("scores", {})
        total = float(scores.get("total", 0.0))
        agg.total_score_sum += total
        agg.latency_sum += float(rec.get("latency_s", 0.0))
        agg.tokens_sum += int(rec.get("total_tokens", 0) or 0)
        for c in _CRITERIA:
            agg.crit_sums[c] += float(scores.get(c, 0.0))
        agg.per_duration[int(rec["duration"])].append(total)
    return aggs


def _winner(aggs: dict[str, ModelAgg], key, *, require_ok: bool = True):
    """Return the model maximizing ``key`` (ignoring models with no ok runs)."""
    candidates = [a for a in aggs.values() if (a.ok_runs > 0 or not require_ok)]
    if not candidates:
        return None
    return max(candidates, key=key)


def build_summary(records: list[dict]) -> dict:
    """Compute leaderboard + category winners as a JSON-serializable dict."""
    aggs = aggregate(records)
    ranked = sorted(aggs.values(), key=lambda a: a.avg_score, reverse=True)

    leaderboard = [
        {
            "rank": i + 1,
            "model": a.model,
            "avg_score": a.avg_score,
            "ok_runs": a.ok_runs,
            "runs": a.runs,
            "avg_speed_s": a.avg_latency,
            "avg_tokens": a.avg_tokens,
            "content_accuracy": a.crit_avg("content_accuracy"),
            "hook_quality": a.crit_avg("hook_quality"),
            "voiceover_naturalness": a.crit_avg("voiceover_naturalness"),
            "virality": a.crit_avg("virality"),
            "ready_to_use": a.crit_avg("ready_to_use"),
        }
        for i, a in enumerate(ranked)
    ]

    ok = {m: a for m, a in aggs.items() if a.ok_runs > 0}

    def name(agg: ModelAgg | None) -> str | None:
        return agg.model if agg else None

    best_overall = _winner(ok, lambda a: a.avg_score)
    best_quality = _winner(
        ok, lambda a: a.crit_avg("content_accuracy")
        + a.crit_avg("voiceover_naturalness") + a.crit_avg("ready_to_use"))
    # Speed: fastest among models scoring at least 60% of the top score.
    if best_overall:
        threshold = best_overall.avg_score * 0.6
        fast_pool = {m: a for m, a in ok.items() if a.avg_score >= threshold}
    else:
        fast_pool = ok
    best_speed = _winner(fast_pool, lambda a: -a.avg_latency) if fast_pool else None
    # Cost: fewest tokens among models scoring >= 60% of top (with token data).
    cost_pool = {m: a for m, a in (fast_pool or ok).items() if a.avg_tokens > 0}
    best_cost = _winner(cost_pool, lambda a: -a.avg_tokens) if cost_pool else None
    best_longform = _winner(ok, lambda a: a.duration_avg(60))
    best_news = _winner(ok, lambda a: a.crit_avg("content_accuracy"))
    best_viral = _winner(
        ok, lambda a: a.crit_avg("virality") + a.crit_avg("hook_quality"))

    winners = {
        "best_overall": name(best_overall),
        "best_quality": name(best_quality),
        "best_speed": name(best_speed),
        "best_cost": name(best_cost),
        "best_long_form_reasoning": name(best_longform),
        "best_news_video_generation": name(best_news),
        "best_viral_content_generation": name(best_viral),
    }
    return {"leaderboard": leaderboard, "winners": winners,
            "model_count": len(aggs)}


def render_markdown(summary: dict, *, title: str = "Model Benchmark Report") -> str:
    """Render the summary dict into a Markdown report string."""
    lines: list[str] = [f"# {title}", ""]
    lines.append(f"Models evaluated: **{summary['model_count']}**")
    lines.append("")

    w = summary["winners"]
    lines.append("## Category Winners")
    lines.append("")
    lines.append("| Category | Model |")
    lines.append("|---|---|")
    label = {
        "best_overall": "Best Overall",
        "best_quality": "Best Quality",
        "best_speed": "Best Speed",
        "best_cost": "Best Cost",
        "best_long_form_reasoning": "Best Long-form Reasoning",
        "best_news_video_generation": "Best News Video Generation",
        "best_viral_content_generation": "Best Viral Content Generation",
    }
    for key, lbl in label.items():
        lines.append(f"| {lbl} | {w.get(key) or '-'} |")
    lines.append("")

    lines.append("## Leaderboard")
    lines.append("")
    lines.append("| Rank | Model | Total Score | Speed (s) | Cost (tok) | "
                 "Acc | Hook | VO | Viral | Ready | OK |")
    lines.append("|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for row in summary["leaderboard"]:
        lines.append(
            f"| {row['rank']} | {row['model']} | {row['avg_score']:.2f} | "
            f"{row['avg_speed_s']:.1f} | {row['avg_tokens']} | "
            f"{row['content_accuracy']:.1f} | {row['hook_quality']:.1f} | "
            f"{row['voiceover_naturalness']:.1f} | {row['virality']:.1f} | "
            f"{row['ready_to_use']:.1f} | {row['ok_runs']}/{row['runs']} |"
        )
    lines.append("")
    lines.append("_Total score is the mean over successful 30s/45s/60s runs "
                 "(max 50). Cost is mean total tokens per run._")
    lines.append("")
    return "\n".join(lines)


def write_reports(checkpoint_path: Path, out_dir: Path) -> dict:
    """Build and persist JSON + Markdown reports from a checkpoint file."""
    from .runner import Checkpoint

    records = Checkpoint(checkpoint_path).load_all()
    summary = build_summary(records)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "benchmark_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    md = render_markdown(summary)
    (out_dir / "benchmark_report.md").write_text(md, encoding="utf-8")
    return summary
