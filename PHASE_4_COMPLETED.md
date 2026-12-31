# Phase 4 Completed — News Crawler

**Completed:** 2026-05-31

## Summary
The news crawler is in place end to end. A per-source token-bucket `RateLimiter` enforces a maximum
of one request per second per source, and a `retry_async` decorator wraps feed fetches in bounded
exponential backoff (3 attempts). `CrawlerService` uses `feedparser` over `httpx` to scan the shipped
Vietnamese and international RSS sources, deduplicates entries with a URL hash and a first-100-character
title hash, seeds the built-in default sources idempotently, and persists new articles with
`status=NEW` while isolating per-entry and per-source failures. A `CrawlScheduler` runs a periodic
crawl every 15 minutes via APScheduler, and a `ManualCrawlWorker` (QThread) runs on-demand crawls off
the UI thread, emitting per-article progress that the News Feed page reflects in real time before
refreshing its article table. A gated integration test crawls the live feeds for ≥100 articles and
checks the per-source request spacing.

## Files created / changed (full paths)

### Crawl utilities + service
- `app/services/rate_limiter.py`
- `app/services/retry.py`
- `app/services/crawler_service.py`

### Worker + scheduler
- `app/workers/crawl_worker.py`

### News Feed wiring
- `app/ui/pages/news_feed.py` (manual-crawl trigger, progress, table refresh)

### Docs & tests
- `docs/commits/PHASE_4_COMMIT.md`
- `tests/unit/test_rate_limiter.py`
- `tests/unit/test_retry.py`
- `tests/unit/test_crawler_service.py`
- `tests/unit/test_ingestion_content_workers.py` (crawl worker/scheduler cases)
- `tests/integration/test_crawler_integration.py` (gated ≥100-article live crawl)
- `CHANGELOG.md` (Phase 4 entry)

### Quality-gate fixes
- None required this pass. The full project-wide gate was already green at the Phase 4 close; no
  Phase 4-scope defects surfaced and no later-phase repairs were needed.

## Test results
Quality gate re-run and verified at Phase 4 completion (`.venv`, Python 3.12.10):
- Phase 4 unit tests: **34 passed, 0 failed** (`test_rate_limiter` 7, `test_retry` 9,
  `test_crawler_service` 18) plus the crawl worker/scheduler cases in
  `test_ingestion_content_workers`.
- Full suite: **463 passed, 2 skipped, 0 failed** (the 2 skips are the gated crawler integration
  tests, run only with `NEWSFLOW_RUN_INTEGRATION=1`).
- Coverage (full suite, project-wide `app`): **91.68%** — threshold 80%. Phase 4 modules:
  `rate_limiter` **100%**, `retry` **100%**, `crawler_service` **93%**, `crawl_worker` **96%**.
- ruff `check app tests`: **0 violations**.
- mypy `--strict`: **0 errors across the full `app` package (93 source files)**.

## Requirements satisfied
- Req 4.1 — shipped RSS sources for Vietnamese (VnExpress, Dân Trí, Thanh Niên, Tuổi Trẻ, Vietnamnet)
  and international (Reuters, BBC, AP News) outlets via `DEFAULT_SOURCES` + idempotent seeding
- Req 4.2 — `CrawlScheduler` scans all active sources every N minutes (configurable, default 15) via
  APScheduler
- Req 4.3 — `ManualCrawlWorker` (QThread) runs a manual crawl on a background thread without freezing
  the UI
- Req 4.4 — duplicate detection via a URL hash and a first-100-character title hash, skipping
  already-stored articles
- Req 4.5 — per-source token-bucket rate limiting to at most 1 request per second per source
- Req 4.6 — `retry_async` retries failed requests up to 3 times with exponential backoff before
  failing
- Req 4.7 — per-article progress emitted during a crawl and reflected in real time on the News Feed
  page
- Req 17.1–17.5 — type hints, ruff, mypy --strict, ≥80% coverage, docstrings
- Req 17.6 — the live crawler integration test (≥100 articles + rate compliance) is gated behind
  the `integration` marker and a `NEWSFLOW_RUN_INTEGRATION` opt-in

## Known limitations
- The shipped `DEFAULT_SOURCES` RSS URLs are best-effort public endpoints; an outlet that changes or
  retires a feed URL will surface as a per-source `CrawlError` (logged and skipped) rather than a
  hard failure. URLs can be updated in `app/services/crawler_service.py` or overridden via seeded
  source rows.
- The crawler persists feed-level fields only (title, URL, summary, author, publish date, hashes);
  full article body and image extraction is Phase 5 (Article Extraction Engine).
- The `QThread.run` wrappers are excluded from coverage by design; their inner coroutines and the
  scheduler wiring are unit-tested directly.

## Quality gate scope note
- The completion gate is run project-wide and is green: ruff clean on `app` + `tests`,
  `mypy --strict` clean across all 93 `app` source files, and full-suite coverage 91.68% (≥80%). The
  Phase 4 crawler modules themselves are 93–100% covered.
- No Phase 4-scope defects surfaced during the gate, so unlike the Phase 2/3 closes no later-phase
  repairs were folded in this pass.

## Dependencies for next phases
- Phase 5 (Article Extraction) consumes the `status=NEW` articles persisted by the crawler, fetching
  each article URL to extract and clean full content and images.
- The `RateLimiter` and `retry_async` utilities introduced here are reused by later network-bound
  stages (extraction, fact-check search, provider calls).
- The News Feed page's `ManualCrawlWorker` wiring and `StatusBar` last-crawl/queue setters (from
  Phase 3) are the integration points for surfacing crawl activity in the UI.

## Environment notes
- Quality gate executed in the project virtual environment `.venv` (Python 3.12.10), which carries
  the pinned toolchain from `pyproject.toml`: ruff 0.8.4, mypy 1.14.0, pytest 8.3.4, pytest-qt 4.4.0,
  pytest-cov 6.0.0, plus the Phase 4 runtime deps APScheduler 3.11.0, feedparser 6.0.11, and
  httpx 0.28.1.
- The crawler integration test is gated behind `@pytest.mark.integration`/`@pytest.mark.slow` and the
  `NEWSFLOW_RUN_INTEGRATION` environment variable, so it is skipped without network access (Req 17.6).
- No git repository is initialized in the workspace, so the commit doc records the intended commit
  rather than a created one.
