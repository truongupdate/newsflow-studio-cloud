# Phase 5 Completed — Article Extraction Engine

**Completed:** 2026-05-31

## Summary
The article extraction engine is in place end to end. `ExtractionService` turns a raw article URL
into clean, structured content: it fetches the HTML with a 30-second `httpx` timeout, strips
boilerplate (ads, scripts, navigation, footer, and class/id-flagged social/comment chrome) via
`clean_html`, and runs a `TrafilaturaExtractor` primary strategy to pull title, author, publish
date, main content, lead image, and images. Each result is language-detected (`detect_language`)
and scored 0..1 by `compute_quality_score` (weighting content length, image count, author, and
date). When the primary result scores below the configurable quality threshold (default 0.6), a
`NewspaperExtractor` (newspaper3k) fallback is tried within a ≤3 attempt budget, and the
best-scoring result that also satisfies the hard minimums (content ≥ 300 characters, title ≥ 10
characters) is returned — otherwise an `ExtractionError` is raised so no under-length article is
ever reported as a success. When an article id and asset store are supplied, every extracted image
is persisted as an `article_assets` row with `origin=AssetOrigin.ARTICLE`, `type="image"`, and
parsed width/height metadata, lead image first. A gated integration test extracts ≥20 real articles
across the shipped sources using the production pipeline.

## Files created / changed (full paths)

### Extraction service
- `app/services/extraction_service.py`

### Docs & tests
- `docs/commits/PHASE_5_COMMIT.md`
- `tests/unit/test_extraction_service.py` (38 tests)
- `tests/integration/test_extraction_integration.py` (gated ≥20-article live extraction)
- `CHANGELOG.md` (Phase 5 entry)

### Quality-gate fixes
- None required this pass. The full project-wide gate was already green at the Phase 5 close; no
  Phase 5-scope defects surfaced and no later-phase repairs were needed.

## Test results
Quality gate re-run and verified at Phase 5 completion (`.venv`, Python 3.12.10):
- Phase 5 unit tests: **38 passed, 0 failed** (`test_extraction_service.py`).
- Full suite: **574 passed, 3 skipped, 0 failed** (the 3 skips are the 2 gated crawler integration
  tests and the 1 gated extraction integration test, run only with `NEWSFLOW_RUN_INTEGRATION=1`).
- Coverage (full suite, project-wide `app`): **91.29%** — threshold 80%. Phase 5 module:
  `extraction_service` **94%** (94.38% in isolation).
- ruff `check app tests`: **0 violations**.
- mypy `--strict`: **0 errors across the full `app` package (105 source files)**.

## Requirements satisfied
- Req 5.1 — `create_html_fetcher` fetches raw article HTML via `httpx.AsyncClient` with a
  30-second timeout (`FETCH_TIMEOUT_SECONDS = 30.0`)
- Req 5.2 — `clean_html` removes ads, scripts, navigation, and footer content (structural
  boilerplate tags plus class/id-flagged ad/social/comment chrome) while preserving the body
- Req 5.3 — `TrafilaturaExtractor` extracts title, author, publish date, main content, lead image,
  and all images
- Req 5.4 — `detect_language` detects the article language (best-effort `langdetect` with a safe
  default)
- Req 5.5 — `compute_quality_score` computes a 0..1 quality score from content length, image count,
  author presence, and date presence
- Req 5.6 — when the quality score is below the configurable threshold (default 0.6) the
  `NewspaperExtractor` fallback is tried within a ≤3 attempt budget
- Req 5.7 — extracted images are persisted as article assets with metadata (width, height,
  origin=ARTICLE, type=image); byte size is deferred to the Visual stage
- Req 5.8 — minimum thresholds enforced: content length ≥ 300 characters and title length ≥ 10
  characters; under-length results never succeed
- Req 17.1–17.5 — type hints, ruff, mypy --strict, ≥80% coverage, docstrings
- Req 17.6 — the live extraction integration test (≥20 articles across sources) is gated behind the
  `integration` marker and a `NEWSFLOW_RUN_INTEGRATION` opt-in

## Known limitations
- **Image byte size is not populated during extraction.** Width/height are read from the `<img>`
  markup when declared, but `size_bytes` requires downloading each image, so it is persisted as
  `None` and left to the Visual stage (Phase 10). The inferred image format is available via
  `extract_image_metadata` but is not written, since the `ArticleAsset` schema has no dedicated
  format column.
- **Language detection is best-effort.** `detect_language` uses `langdetect` when available and
  falls back to a default code on failure or when the library is missing, so extraction never
  crashes on language alone but may default to `en` for very short or ambiguous text.
- **Image discovery is markup-based.** `extract_images` is a lightweight regex/`<img>` scan over the
  fetched HTML; images injected purely by client-side JavaScript after load are not seen, since the
  fetcher retrieves server-rendered HTML only.
- **Real outlets are flaky.** The gated integration test tolerates per-article fetch/parse failures
  via a ≥60% success-ratio bound while still requiring ≥20 fully extracted articles across ≥2
  sources, so it does not demand perfection from live pages.

## Quality gate scope note
- The completion gate is run project-wide and is green: ruff clean on `app` + `tests`,
  `mypy --strict` clean across all 105 `app` source files, and full-suite coverage 91.29% (≥80%).
  The Phase 5 extraction module itself is 94% covered.
- No Phase 5-scope defects surfaced during the gate, so unlike the Phase 2/3 closes no later-phase
  repairs were folded in this pass.

## Dependencies for next phases
- Phase 6 (Viral Scoring) consumes the cleaned title, content, and detected language produced by
  the extraction engine to send to the AI provider and to drive rule-based fallback scoring.
- Phase 7 (Fact Check) uses the extracted content and title for cross-source similarity comparison.
- Phase 10 (Visual Generator) consumes the persisted `article_assets` (origin=ARTICLE images) as the
  highest-priority visual source and backfills the `size_bytes` left `None` here.
- The injectable `HtmlFetcher` port and the `Extractor`/`AssetStore` Protocols established here keep
  later network- and persistence-bound stages testable without touching the network or SQLAlchemy.

## Environment notes
- Quality gate executed in the project virtual environment `.venv` (Python 3.12.10), which carries
  the pinned toolchain from `pyproject.toml`: ruff 0.8.4, mypy 1.14.0, pytest 8.3.4, pytest-qt 4.4.0,
  pytest-cov 6.0.0, plus the Phase 5 runtime deps trafilatura, newspaper3k, beautifulsoup4 + lxml,
  langdetect, and httpx 0.28.1.
- The extraction integration test is gated behind `@pytest.mark.integration`/`@pytest.mark.slow` and
  the `NEWSFLOW_RUN_INTEGRATION` environment variable, so it is skipped without network access
  (Req 17.6).
- No git repository is initialized in the workspace, so the commit doc records the intended commit
  rather than a created one.
