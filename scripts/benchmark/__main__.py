"""CLI entrypoint for the model benchmark.

File: scripts/benchmark/__main__.py
Purpose: Orchestrate a full benchmark run end to end: load router config,
    discover every model, pick a real crawled article as the standard input,
    then run each (model x duration) generation sequentially with checkpointing
    so the run resumes after rate-limit interruptions. On completion (or when
    --report-only is passed) it writes the JSON + Markdown ranking reports.

Usage:
    python -m scripts.benchmark                 # full run, all models
    python -m scripts.benchmark --limit 5       # only first 5 models (smoke)
    python -m scripts.benchmark --include kr/   # only models matching regex
    python -m scripts.benchmark --report-only   # just (re)build the report
    python -m scripts.benchmark --fresh         # ignore/rotate old checkpoint
Author: NewsFlow AI Team
Date: 2026-06-02
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx

from .report import write_reports
from .runner import (
    DURATIONS,
    CallResult,
    Checkpoint,
    call_model,
    discover_models,
    is_skippable_error,
    load_router_config,
    rescore_checkpoint,
)
from .schema import BenchmarkArticle

_OUT_DIR = Path("output/benchmark")
_CHECKPOINT = _OUT_DIR / "checkpoint.jsonl"
_LOG_FILE = _OUT_DIR / "benchmark.log"


def _load_article(db_path: str, article_id: int | None) -> BenchmarkArticle:
    """Load a real crawled article (longest by default) as benchmark input."""
    con = sqlite3.connect(db_path)
    try:
        cur = con.cursor()
        if article_id is not None:
            cur.execute(
                "SELECT title, content, language FROM articles WHERE id=?",
                (article_id,))
            row = cur.fetchone()
        else:
            cur.execute(
                "SELECT title, content, language FROM articles "
                "WHERE content IS NOT NULL AND length(content) > 500 "
                "ORDER BY length(content) DESC LIMIT 1")
            row = cur.fetchone()
    finally:
        con.close()
    if not row:
        raise SystemExit("No suitable article found in the database.")
    title, content, language = row
    return BenchmarkArticle(title=title, content=content,
                            language=language or "vi")


def _make_logger(log_path: Path):
    """Return a logger that writes to stdout + the log file."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    fh = log_path.open("a", encoding="utf-8")

    def log(msg: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{stamp}] {msg}"
        print(line, flush=True)
        fh.write(line + "\n")
        fh.flush()

    return log, fh


def main(argv: list[str] | None = None) -> int:
    """Run the benchmark CLI."""
    parser = argparse.ArgumentParser(description="Benchmark router models for "
                                     "short-form video script generation.")
    parser.add_argument("--db", default="data/newsflow.db")
    parser.add_argument("--article-id", type=int, default=None,
                        help="Use a specific article id (default: longest).")
    parser.add_argument("--limit", type=int, default=None,
                        help="Only benchmark the first N models.")
    parser.add_argument("--include", default=None,
                        help="Regex; keep only matching model ids.")
    parser.add_argument("--exclude", default=None,
                        help="Regex; drop matching model ids.")
    parser.add_argument("--durations", default=None,
                        help="Comma list overriding 30,45,60.")
    parser.add_argument("--report-only", action="store_true",
                        help="Skip running; rebuild reports from checkpoint.")
    parser.add_argument("--rescore", action="store_true",
                        help="Recompute scores from stored outputs, then "
                             "rebuild reports (no API calls).")
    parser.add_argument("--fresh", action="store_true",
                        help="Rotate the existing checkpoint before running.")
    args = parser.parse_args(argv)

    _OUT_DIR.mkdir(parents=True, exist_ok=True)
    log, fh = _make_logger(_LOG_FILE)

    try:
        if args.rescore:
            article = _load_article(args.db, args.article_id)
            n = rescore_checkpoint(_CHECKPOINT, article)
            summary = write_reports(_CHECKPOINT, _OUT_DIR)
            log(f"Re-scored {n} records. "
                f"Best overall: {summary['winners']['best_overall']}")
            return 0

        if args.report_only:
            summary = write_reports(_CHECKPOINT, _OUT_DIR)
            log(f"Report rebuilt: {summary['model_count']} models. "
                f"Best overall: {summary['winners']['best_overall']}")
            return 0

        if args.fresh and _CHECKPOINT.exists():
            backup = _CHECKPOINT.with_suffix(
                f".{int(time.time())}.bak")
            _CHECKPOINT.rename(backup)
            log(f"Rotated old checkpoint -> {backup.name}")

        cfg = load_router_config(args.db)
        log(f"Router: {cfg.base_url}")
        article = _load_article(args.db, args.article_id)
        log(f"Input article: {article.title!r} "
            f"({len(article.content)} chars, lang={article.language})")

        durations = (tuple(int(x) for x in args.durations.split(","))
                     if args.durations else DURATIONS)

        models = discover_models(cfg, include_pattern=args.include,
                                exclude_pattern=args.exclude)
        if args.limit:
            models = models[: args.limit]
        log(f"Discovered {len(models)} models; durations={durations}")

        checkpoint = Checkpoint(_CHECKPOINT)
        total_pairs = len(models) * len(durations)
        done_pairs = sum(1 for m in models for d in durations
                        if checkpoint.is_done(m, d))
        log(f"Total (model x duration) pairs: {total_pairs}; "
            f"already done: {done_pairs}")

        with httpx.Client() as client:
            for mi, model in enumerate(models, start=1):
                dead = ""
                for duration in durations:
                    if checkpoint.is_done(model, duration):
                        continue
                    if dead:
                        # First duration was skippable (dead/unresponsive):
                        # skip the rest without spending more calls.
                        checkpoint.append(CallResult(
                            model=model, duration=duration, ok=False,
                            error=f"skipped ({dead[:80]})"))
                        log(f"    skip {model} @ {duration}s")
                        continue
                    log(f"[{mi}/{len(models)}] {model} @ {duration}s ...")
                    result = call_model(client, cfg, model, article,
                                       duration, log=log)
                    checkpoint.append(result)
                    if result.ok:
                        log(f"    OK  score={result.scores.get('total')} "
                            f"lat={result.latency_s:.1f}s "
                            f"tok={result.total_tokens}")
                    else:
                        log(f"    FAIL {result.error[:120]}")
                        if duration == durations[0] and is_skippable_error(
                                result.error):
                            dead = result.error

        summary = write_reports(_CHECKPOINT, _OUT_DIR)
        log("=" * 60)
        log(f"DONE. Models: {summary['model_count']}. "
            f"Best overall: {summary['winners']['best_overall']}")
        log(f"Reports: {_OUT_DIR/'benchmark_report.md'}")
        return 0
    finally:
        fh.close()


if __name__ == "__main__":
    sys.exit(main())
