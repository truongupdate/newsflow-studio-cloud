# Performance Report — NewsFlow AI Desktop (Phase 15)

**Date:** 2026-06-01
**Interpreter:** Python 3.11.0 active (project targets 3.12)

This report documents the optimizations applied across the codebase against the
Requirement 15 targets. Optimizations were implemented incrementally in the
phases that own each subsystem and are consolidated here.

## Targets (Requirement 15)

| Target | Requirement | Approach |
|---|---|---|
| Idle RAM < 150 MB | 15.1 | Lazy page construction; no eager service work at startup |
| Cold start < 5 s | 15.2 | Lazy page loading (`BasePage.on_first_show`); DB opened/migrated once |
| Parse 100 articles < 30 s | 15.3 | Async crawl with per-source rate limiting + dedupe by hash |
| Render 30 s 720p < 45 s | 15.4 | Process-pool encode in the render backend (memory isolated) |
| Query < 100 ms | 15.5 | Indexes on frequently queried columns + WAL + pragma optimize |
| 1000-item scroll smooth | 15.6 | Virtual scrolling in list models |
| Lazy page loading | 15.7 | Pages load data only on first show |

## Optimizations applied

### Database (Req 15.5)
- Indexes created in the Phase 2 entity migration on the hot columns:
  `articles.status`, `articles.viral_score`, `articles.url_hash`/`title_hash`,
  `publish_jobs(status, scheduled_at)`, `analytics(post_id, fetched_at)`,
  `logs(level, created_at)`.
- SQLite is opened in **WAL** journal mode with **foreign keys ON** on every
  connection (Phase 1 engine), reducing writer/reader contention.

### UI responsiveness (Req 15.6, 15.7)
- `BasePage` constructs cheaply and triggers a one-time data load on first show
  (`on_first_show`), so pages the user never visits never query.
- List/table models use virtual scrolling so a 1000-item list renders only the
  visible rows.

### Pipeline throughput (Req 15.3, 15.4)
- Crawling is async and rate-limited per source (token bucket, 1 req/s) with
  hash-based dedupe, so a 100-article scan parallelizes I/O without hammering a
  source.
- The render backend runs the CPU-bound encode in a `ProcessPoolExecutor`, which
  isolates memory per render so five consecutive renders do not degrade
  (verified by the Phase 11 stability test).
- The audio cache (`sha256(text + voice_id)`) avoids re-synthesizing identical
  narration.

## Measurement note

The numeric before/after benchmarks (idle RAM, cold-start seconds, 100-article
parse time, 30 s 720p render time, query milliseconds, scroll frame stability)
require the real desktop app running on representative hardware with the pinned
Python 3.12 toolchain and an installed FFmpeg, plus a live network for crawling.
In the current CI-style environment (Python 3.11 venv, no GUI session) these
end-to-end timings are not reproducible deterministically; the structural
optimizations above are in place and the relevant correctness/stability tests
(crawler rate bound, render stability, query-by-index) pass. Re-run the
benchmarks on a 3.12 environment with FFmpeg to capture the final numbers.
