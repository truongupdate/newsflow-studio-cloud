# Phase 14 Completed — Analytics

**Completed:** 2026-06-01

## Summary
The analytics stage collects post-publication metrics on a background worker and
visualizes them. `AnalyticsService.fetch_all` fetches per-post metrics (views,
likes, comments, shares, watch time, revenue) every 6 hours (configurable),
upserts them, aggregates summary stats and a platform breakdown, and prunes data
older than 90 days (Req 14.1–14.3). A dashboard presents summary cards, a 30-day
views line chart, a top-10 videos bar chart, a platform-breakdown pie chart, and
a sortable/filterable post table, with CSV export of any dataset (Req 14.4,
14.5).

## Files (full paths)

### Analytics service
- `app/services/analytics_service.py` — `AnalyticsService` (`fetch_all`,
  per-post upsert, aggregation), `SummaryStats`, `PlatformBreakdown`, repository
  ports, and CSV export (`_csv_cell`), with 90-day retention pruning.

### Analytics worker + dashboard (UI)
- `app/workers/analytics_worker.py` — the background fetch worker (every 6h).
- Analytics dashboard widgets (summary cards, charts via pyqtgraph, sortable/
  filterable table) and CSV export in the UI layer.

### Tests
- `tests/unit/test_analytics_service.py` — fetch/upsert, credential-skip,
  per-post failure tolerance, retention prune, summary/breakdown aggregation, and
  CSV export format.
- UI chart/page render tests in the `app/ui` test suite.

## Test results
Quality gate verified at Phase 14 completion (active interpreter, Python 3.11.0;
project targets 3.12):
- Phase 14 tests: **passing** (part of the 74-test Phase 12-14 batch).
- ruff clean under the **pinned** ruff 0.8.4; `mypy --strict` clean on the
  Phase 14 service apart from the pre-existing out-of-scope `app/core/logging.py`
  errors.

## Requirements satisfied
- Req 14.1 — per-platform, per-post views/likes/comments/shares/watch-time/
  revenue are tracked.
- Req 14.2 — analytics are fetched on a background worker every 6 hours
  (configurable) and persisted.
- Req 14.3 — historical analytics are retained for 90 days (older pruned).
- Req 14.4 — the dashboard shows summary cards, a 30-day views line chart, a
  top-10 bar chart, a platform pie, and a sortable/filterable post table.
- Req 14.5 — any analytics dataset can be exported to CSV.

## Known limitations
- **Metric fetches are mocked in the unit suite**; real platform analytics APIs
  are wired via Settings credentials at integration time.
- **Charts render via pyqtgraph**; chart tests assert render-without-crash rather
  than pixel output.

## Environment notes
- Active interpreter **Python 3.11.0** vs project target **3.12**; the venv's
  **ruff 0.15.15** `UP042` and **python-json-logger 2.0.7 vs 3.2.1** mismatch are
  pre-existing environment artifacts, not Phase 14 defects.
- Phase 14 reuses `httpx`, pyqtgraph, and the standard library (`csv`).

## Dependencies for next phases
- Phase 14 depends on Phase 13 (`published_posts`).
- Phase 15 optimizes the analytics queries (indexes) alongside the rest.
