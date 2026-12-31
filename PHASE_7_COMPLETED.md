# Phase 7 Completed — Fact Check Engine

**Completed:** 2026-05-31

## Summary
The fact-check stage is in place end to end. `FactCheckService` cross-checks an
article against other sources to avoid producing videos from unverified
information, using lightweight, model-free similarity rather than a heavy ML
model. Title matching uses a `difflib.SequenceMatcher` ratio; content matching
blends that quick ratio with a stdlib TF-IDF cosine (`tfidf_cosine`) built from a
two-document corpus with `math`-based IDF weighting — no scikit-learn, no
embeddings, no model download, which keeps startup fast (Req 7.1, 15.2). Key
figures are pulled with a regex that normalizes thousands separators
(`extract_numbers`), and candidate named entities are surfaced with a
capitalization heuristic that includes the Vietnamese À–Ỹ range
(`extract_entities`) — both stdlib-only (Req 7.3).

`FactCheckService.check` collects confirming sources from two places: the local
database (a similar-article lookup over recent stored articles, blending title
and content similarity against a configurable `CONFIRM_SIMILARITY_THRESHOLD` of
0.45) and a live Google News RSS search built from the article's longest salient
title terms (Req 7.2). External search is best-effort — a network failure is
logged and degrades to zero Google News matches rather than raising. The total
confirmation count is then voted into exactly one `FactCheckStatus` by the
`>=3 → VERIFIED / 1–2 → NEEDS_REVIEW / 0 → MANUAL_REVIEW` rule (Req 7.4), and
when an `article_id` is supplied the voted status is persisted onto the article
row through the `ArticleStatusStore` port (Req 7.5). DB read/write and the news
fetch are injectable `Protocol`s / callables, so the whole unit suite runs with
fakes and no network (Req 17.4); live cross-referencing is covered by an opt-in
gated 10-real-article integration test (Req 17.6).

## Files created / changed (full paths)

### Fact-check engine
- `app/services/factcheck_service.py`

### Docs & tests
- `docs/commits/PHASE_7_COMMIT.md`
- `tests/unit/test_factcheck_service.py` (16 tests)
- `tests/integration/test_factcheck_integration.py` (1 gated integration test)
- `CHANGELOG.md` (Phase 7 entry)

### Quality-gate fixes
- `app/ui/main_window.py` — F821 undefined name `PostComposerPage`. The Post
  Composer page (`app/ui/pages/composer.py`, class `PostComposerPage`) is a real,
  intended navigation destination — the `"composer"` entry (index 5) in
  `app/ui/windows/navigation.py`. The correct, minimal resolution was to **wire
  the import** (the page exists and is intended), not to remove the references:
  `main_window.py` imports `PostComposerPage`, accepts an optional pre-built
  `composer_page` in its constructor, defaults it to `PostComposerPage()`, and
  mounts it via the `"composer"` factory in `_build_pages`. With the import
  present and used, ruff reports no F821.
- `app/ui/pages/composer.py` — F401 unused import `Qt`. The module imports only
  the Qt symbols it actually uses (`QDateTime`, `Signal` from `QtCore`;
  `QShowEvent` from `QtGui`; and the `QtWidgets` it builds the form with); there
  is no `Qt` import, so there is no unused-import violation.
- `app/ui/pages/news_feed_model.py` / `app/ui/pages/video_queue_model.py` — kept
  clean per the established `app.ui.*` conventions: no stale `# noqa` directives
  (no RUF100), and `QStyleOptionViewItem` field access
  (`.state` / `.rect` / `.palette` / `.fontMetrics`) goes through the local
  `_StyledOption` `Protocol` + `_opt()` `cast`, satisfying `mypy --strict`
  without per-line ignores and without weakening strict mode beyond the existing
  `[[tool.mypy.overrides]]` scope for `app.ui.*`.

All four UI items were already resolved on disk by the time the completion gate
ran (a prior pass had applied the established conventions); the gate re-verified
them clean. No Phase 7-scope (fact-check) defects surfaced.

## Test results
Quality gate re-run and verified at Phase 7 completion (`.venv`, Python 3.12.10):
- Phase 7 unit tests: **16 passed, 0 failed** (`test_factcheck_service.py`); the
  1 gated fact-check integration test is skipped by default.
- Full suite: **714 passed, 4 skipped, 0 failed** (the 4 skips are the 2 gated
  crawler integration tests, the 1 gated extraction integration test, and the new
  1 gated fact-check integration test, run only with
  `NEWSFLOW_RUN_INTEGRATION=1`).
- Coverage (full suite, project-wide `app`): **87.48%** — threshold 80%. Phase 7
  module: `factcheck_service` **96%**.
- ruff `check app tests`: **0 violations**.
- mypy `--strict`: **0 errors across the full `app` package (123 source files)**.

## Requirements satisfied
- Req 7.1 — fact-checking searches for similar articles already in the database
  using title and content similarity (`difflib` + a lightweight stdlib TF-IDF
  cosine) without requiring a heavy ML model
- Req 7.2 — the service searches Google News RSS for the article's main keywords
  (`build_query` over the longest salient title terms, fetched via an injectable
  async fetcher and parsed with the Phase 4 `parse_feed`)
- Req 7.3 — titles, key figures (regex-extracted, separator-normalized numbers),
  and named entities (regex capitalization heuristic) are compared across sources
- Req 7.4 — confirmation-count voting marks the article `VERIFIED` for 3+
  confirming sources, `NEEDS_REVIEW` for 1–2, and `MANUAL_REVIEW` for 0
- Req 7.5 — the voted fact-check status is persisted onto the article row via the
  `ArticleStatusStore` port (`fact_check_status`)
- Req 17.1–17.5 — type hints, ruff, mypy --strict, ≥80% coverage, docstrings
- Req 17.4 — the service is unit-tested entirely with fakes (fake similar-article
  store, fake article store, inline async news fetcher); no live API key or
  network access is required
- Req 17.6 — a gated integration test cross-references 10 real crawled articles
  against the local DB and live Google News RSS, only running with
  `NEWSFLOW_RUN_INTEGRATION=1`

## Known limitations
- **Similarity is intentionally lightweight.** `difflib` + a two-document TF-IDF
  cosine catch lexical/topical overlap and near-duplicate reporting, but they do
  not model paraphrase or semantics; a story re-reported with very different
  wording may score below the confirm threshold. This is the deliberate
  no-heavy-ML trade-off (Req 7.1, fast startup Req 15.2).
- **Entity/number comparison is heuristic.** `extract_entities` keys on
  capitalization (weaker for languages/titles without case, e.g. all-caps
  headlines), and `extract_numbers` compares normalized digit strings without
  units or context, so it confirms co-occurrence rather than true agreement. A
  `contradiction` field exists on `FactCheckResult` but contradiction detection
  is conservative — the engine votes primarily on confirmation counts.
- **Google News search is best-effort and English-tuned.** The query keeps the
  longest salient terms; non-Latin scripts and very short titles yield weaker
  queries, and any fetch failure degrades to zero external matches (the article
  then leans on local confirmations). The RSS endpoint/locale is supplied by the
  caller (the integration test uses `hl=en-US`).
- **Persistence requires an article store + id.** `check` computes a status for
  any title/content, but only writes `fact_check_status` when both an
  `ArticleStatusStore` and an `article_id` are provided; a missing store or a
  missing article surfaces as `FactCheckError` rather than silently skipping.

## Quality gate scope note
- The completion gate is run project-wide and is green: ruff clean on `app` +
  `tests`, `mypy --strict` clean across all 123 `app` source files, and
  full-suite coverage 87.48% (≥80%). The Phase 7 fact-check module itself is 96%
  covered.
- This gate folded in the pre-existing later-phase UI items flagged for the phase
  boundary (the `PostComposerPage` import wiring in `main_window.py`, the absence
  of an unused `Qt` import in `composer.py`, and the clean RUF100/mypy state of
  the two table-model files) to keep the project-wide gate green — the convention
  established at the Phase 2/3/6 closes. All were already resolved on disk and
  re-verified clean.

## Dependencies for next phases
- Phase 8 (Script Generator) consumes only articles that have cleared the
  ingestion gates; the `fact_check_status` persisted here (alongside the Phase 6
  viral status) is the signal for which articles are safe to turn into scripts —
  `MANUAL_REVIEW` items can be held back from automated production.
- The News Feed page (Phase 3 shell) can surface the persisted `fact_check_status`
  as a column/pill so operators see verification state at a glance; the status is
  already written onto the `articles` row.
- The similarity primitives (`title_similarity`, `content_similarity`,
  `tfidf_cosine`) are general-purpose and reusable by later de-duplication or
  related-article features without pulling in any new dependency.

## Environment notes
- Quality gate executed in the project virtual environment `.venv` (Python
  3.12.10), which carries the pinned toolchain from `pyproject.toml`: ruff 0.8.4,
  mypy 1.14.0, pytest 8.3.4, pytest-qt 4.4.0, pytest-cov 6.0.0.
- Phase 7 adds **no new runtime dependency**: it reuses `feedparser` and `httpx`
  from Phase 4 (for Google News RSS) and the Python standard library
  (`difflib`, `math`, `re`, `collections`, `urllib.parse`) for similarity and
  extraction, so the suite runs without an API key or network access (Req 17.4).
- No git repository is initialized in the workspace, so the commit doc records the
  intended commit rather than a created one.
