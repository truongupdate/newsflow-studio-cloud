# Phase 6 Completed — Viral Scoring AI

**Completed:** 2026-05-31

## Summary
The viral scoring stage is in place end to end. A shared `AIProvider` protocol
(`async complete_json(system, user, schema) -> schema`) defines the single AI
contract used by both the ingestion stream (viral scoring) and the later
content-generation stream (script generation). An OpenAI-backed implementation
calls JSON-mode chat completions, validates the response into a Pydantic schema
(tolerating Markdown code-fence wrapping), and normalizes every failure to
`AIProviderError`; its async client is injectable so the provider is unit-tested
with a fake client and never touches the network. A `ProviderRegistry` holds an
ordered, primary-first fallback chain and tries each provider in turn, falling
through on failure and raising only when all configured providers fail.

`ViralScoringService` turns an article's title/summary/category-hint into a
structured `ViralResult` (score 0–100, category, reason, urgency 0–10, keywords).
It prefers the AI provider but never raises on provider failure: any
`AIProviderError` (or unexpected error) is caught and logged and a deterministic
`RuleBasedScorer` takes over, combining per-category base scores
(`CATEGORY_BASE_SCORES`) with an urgency bonus and clamping to `[0, 100]`.
Category detection classifies text into the nine `NewsCategory` values using
bilingual (English + Vietnamese) keyword hints. Every scored article is then
partitioned by `resolve_status` into exactly one of `approved_for_render`
(`score >= threshold`) or `low_viral_score`, and the approval threshold (default
60) is adjustable at runtime for the Settings control.

## Files created / changed (full paths)

### AI provider abstraction
- `app/services/providers/ai_provider.py`

### Viral scoring service
- `app/services/viral_scoring_service.py`

### Docs & tests
- `docs/commits/PHASE_6_COMMIT.md`
- `tests/unit/test_ai_provider.py` (17 tests)
- `tests/unit/test_viral_scoring_service.py` (12 tests)
- `CHANGELOG.md` (Phase 6 entry)

### Quality-gate fixes
- `app/ui/pages/news_feed_model.py` — the unused `# noqa: B008` directives on the
  `QModelIndex()` default-argument model methods (`rowCount`, `columnCount`,
  `canFetchMore`, `fetchMore`) were no longer needed (`B008` is globally ignored
  in `pyproject.toml`) and are removed, clearing the 4 RUF100 violations.
- `app/ui/pages/video_queue_model.py` — delegate paint methods read the
  `QStyleOptionViewItem` fields (`.state`, `.rect`, `.palette`, `.fontMetrics`)
  through a local `_StyledOption` `Protocol` and an `_opt()` `cast`, resolving the
  ~11 `mypy --strict` attribute errors caused by PySide6's incomplete
  `QStyleOption` stubs. This follows the project's established pattern for stub
  gaps and stays scoped to `app.ui.*` (matching the existing
  `[[tool.mypy.overrides]]` for `app.ui.*`), so strict mode is not weakened
  elsewhere. `news_feed_model.py` uses the same convention.

Both fixes were already present on disk when the completion gate ran (a prior
pass had applied the established conventions); the gate re-verified them clean.
No Phase 6-scope (viral scoring / AI provider) defects surfaced.

## Test results
Quality gate re-run and verified at Phase 6 completion (`.venv`, Python 3.12.10):
- Phase 6 unit tests: **29 passed, 0 failed** (`test_ai_provider.py` 17 +
  `test_viral_scoring_service.py` 12).
- Full suite: **674 passed, 3 skipped, 0 failed** (the 3 skips are the 2 gated
  crawler integration tests and the 1 gated extraction integration test, run only
  with `NEWSFLOW_RUN_INTEGRATION=1`).
- Coverage (full suite, project-wide `app`): **87.60%** — threshold 80%. Phase 6
  modules: `viral_scoring_service` **99%**, `providers/ai_provider` **92%**.
- ruff `check app tests`: **0 violations**.
- mypy `--strict`: **0 errors across the full `app` package (119 source files)**.

## Requirements satisfied
- Req 6.1 — articles are classified into the nine categories (Accident, Fire,
  Showbiz, Drama, Technology, Sports, Business, Politics, Other), each with a
  configurable base score from `CATEGORY_BASE_SCORES`
- Req 6.2 — scoring sends title, summary, and category hint to an AI provider and
  receives a JSON result containing score, category, reason, urgency, and
  keywords (the `ViralResult` schema), via the `AIProvider.complete_json`
  contract and `OpenAIProvider`
- Req 6.3 — on AI provider failure the service falls back to the deterministic
  `RuleBasedScorer` (and the `ProviderRegistry` additionally falls through
  configured providers before failing)
- Req 6.4 — `resolve_status` sets `approved_for_render` when `score >= threshold`
  (default 60) and `low_viral_score` otherwise — an exhaustive, mutually
  exclusive partition (Correctness Property 4)
- Req 6.5 — the viral score threshold is adjustable at runtime via `set_threshold`
  (validated to `[0, 100]`), backing the Settings control
- Req 17.1–17.5 — type hints, ruff, mypy --strict, ≥80% coverage, docstrings
- Req 17.4 — the AI provider is mocked in unit tests (fake async client / fake
  provider); no live API key or network access is required

## Known limitations
- **AI scoring quality depends on the provider/model.** The service guarantees a
  result and a valid status partition, but the *numeric* score and category for
  the AI path are only as good as the configured model; the rule-based fallback
  is intentionally coarse (category base score + urgency keywords) and is meant
  as a floor, not a replacement for the AI scorer.
- **Category detection is keyword-based.** `detect_category` and the rule-based
  keyword sets cover common English and Vietnamese cues; novel phrasings or other
  languages may fall through to `OTHER`, which carries the lowest base score.
- **No persistence in this phase.** The service computes `ViralResult` and the
  target `ArticleStatus`; wiring the score/status onto the `articles` row and
  surfacing the threshold control in the Settings UI is left to the integration
  that consumes this service (the repositories and Settings manager already
  exist from Phases 1–2).
- **OpenAI is the only shipped provider.** `build_default_registry` registers
  OpenAI as primary; additional providers can be registered under the same
  protocol, but none ship in Phase 6.

## Quality gate scope note
- The completion gate is run project-wide and is green: ruff clean on `app` +
  `tests`, `mypy --strict` clean across all 119 `app` source files, and
  full-suite coverage 87.60% (≥80%). The Phase 6 scoring module itself is 99%
  covered and the AI provider module 92%.
- Unlike the Phase 5 close (which needed no repairs), this gate folded in the two
  pre-existing later-phase UI fixes documented above to keep the project-wide
  gate green at the phase boundary — the convention established at the Phase 2/3
  closes.

## Dependencies for next phases
- Phase 7 (Fact Check) runs alongside scoring on the same extracted title/content
  and persists its own status; the scoring status produced here gates which
  articles proceed to production.
- Phase 8 (Script Generator) reuses the exact `AIProvider` protocol, `OpenAIProvider`,
  `ProviderRegistry`, and `parse_into_schema` introduced here for structured
  script generation — the abstraction was deliberately built shared.
- The Settings page (Phase 3 shell) will bind to `ViralScoringService.set_threshold`
  to expose the Req 6.5 threshold control.

## Environment notes
- Quality gate executed in the project virtual environment `.venv` (Python 3.12.10),
  which carries the pinned toolchain from `pyproject.toml`: ruff 0.8.4, mypy 1.14.0,
  pytest 8.3.4, pytest-qt 4.4.0, pytest-cov 6.0.0, plus the Phase 6 runtime dep
  openai 1.58.1.
- The OpenAI provider is exercised only through a fake async client, so the suite
  runs without an API key or network access (Req 17.4).
- No git repository is initialized in the workspace, so the commit doc records the
  intended commit rather than a created one.
