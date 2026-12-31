# Changelog

All notable changes to NewsFlow AI Desktop are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/) and the project uses semantic versioning.

## [Video Studio Refactor] 2026-06-02 — Unified video workspace

### Changed
- Consolidated the former **Video Queue** and **Renderer** tabs into a single **Video Studio**
  workspace (`app/ui/pages/video_studio.py`). Selecting a video now renders in place — no more
  tab-switching to a separate Renderer to pick a template/resolution again.
- `app/ui/windows/navigation.py`: removed the `renderer` nav item, replaced `video_queue` with
  `video_studio`, relabeled the content destination to "Content Studio", and re-sequenced nav
  indices/shortcuts contiguously.
- `app/bootstrap.py`: attaches `VideoRepository` (+ `RenderService` when available) to the Video
  Studio and routes "open video" to in-place render.
- Reused unchanged: the render engine, workers, services, repositories, DB models, and
  `app/ui/pages/video_queue_model.py` (table model + delegates).

### Removed
- `app/ui/pages/renderer.py` and `app/ui/pages/video_queue.py` (folded into Video Studio; no
  remaining references). Their unit tests in `tests/unit/test_ui_pages.py` were removed in favor of
  `tests/unit/test_video_studio_page.py`.

## [Phase 1] 2026-05-31 — Project Foundation

### Added
- Project scaffolding: `app/` Clean Architecture package tree, `tests/`, `docs/`, `scripts/`.
- `pyproject.toml` with pinned runtime/dev dependencies and tool configuration for ruff,
  mypy (strict), pytest (asyncio + qt), and coverage (fail-under 80%).
- `app/core/exceptions.py`: rooted `NewsFlowError` exception hierarchy for all layers.
- `app/core/constants.py`: status enumerations (article, fact-check, render, publish), script
  durations, asset origins, platforms, news categories with base viral scores, and tunable defaults.
- `app/core/config.py`: `AppConfig` (pydantic-settings) with a custom YAML settings source and a
  defaults < YAML < env < runtime-override precedence chain; fail-fast `ConfigError` on invalid
  values; `require()` helper for runtime-required values.
- `app/core/logging.py`: rotating file handler, console handler, optional JSON formatter, and
  `run_id` correlation via contextvars.
- `app/core/settings.py`: `SettingsManager` persisting typed key/value settings to SQLite with an
  in-memory cache and JSON support.
- `app/database/base.py`: `Base` declarative class plus id/timestamp mixins.
- `app/database/engine.py`: synchronous and asynchronous SQLite engines that enable WAL journaling
  and foreign-key enforcement on every connection.
- `app/database/session.py`: `SessionManager` with plain-session and commit/rollback transaction
  context managers.
- `app/database/migrator.py`: programmatic Alembic upgrade/downgrade and current-revision query.
- Alembic environment (`env.py`, `script.py.mako`) and the baseline migration creating the
  `settings` table.
- `app/ui/theme/`: dark (default) and light palettes plus a `ThemeEngine` that generates and
  applies QSS and toggles themes.

### Fixed
- Configuration precedence: environment variables now correctly override YAML file values via a
  dedicated low-priority YAML settings source.

### Quality
- 43 unit tests passing, 97% coverage, ruff clean, mypy --strict clean.

## [Phase 2] 2026-05-31 — Database Layer

### Added
- SQLAlchemy 2.0 ORM models for every entity: `NewsSource`, `Article`, `ArticleAsset`, `Script`,
  `Voice`, `Video`, `Thumbnail`, `PublishJob`, `PublishedPost`, `Analytics`, `PublishAccount`,
  `LogEntry` (plus the Phase 1 `Setting`), using `Mapped`/`mapped_column`, JSON columns,
  relationships, and portable string-enum columns from `app/core/constants.py`.
- `app/database/models/_enum.py`: `str_enum_column` helper persisting enum values as VARCHAR.
- Alembic entity migration `1d7516f0e844_entity_schema` creating all tables and the Req 15.5
  indexes (`articles.status`, `articles.viral_score`, `articles.url_hash`/`title_hash`,
  `publish_jobs(status, scheduled_at)`, `analytics(post_id, fetched_at)`, `logs(level, created_at)`),
  with `down_revision` pointing at the Phase 1 baseline.
- `app/repositories/base.py`: generic async `BaseRepository[ModelT]` with create/get/update/delete/
  list (filters, order_by, descending, limit, offset) and count, opening its own session per call
  and running writes transactionally.
- Per-entity repositories with domain queries: `ArticleRepository.exists_by_hash`/`list_approved`,
  `PublishJobRepository.due_jobs`/`list_retryable_failed`, `VoiceRepository.find_by_text_hash`,
  `AnalyticsRepository.prune_older_than`, `NewsSourceRepository.list_active`, and `list_for_*`
  helpers for assets/scripts/videos/thumbnails.
- `app/repositories/__init__.py`: public API re-exporting all repositories.
- `docs/CONTRACTS.md`: cross-stream source of truth for model names and repository signatures.
- `tests/integration/test_concurrency.py`: concurrent and mixed-table writes plus read/write
  interleave, asserting no deadlock and consistent final state (Req 2.7).

### Changed
- `BaseRepository.__init__` now takes `session_factory: Callable[[], AsyncSession]` (per the design
  and cross-stream interface contract) instead of a `SessionManager`.

### Fixed
- Migration drift: `logs.module` is now `NOT NULL` and `ix_logs_level_created` is created, so
  Alembic autogenerate reports no difference between models and migrations.
- Logging import resilience: `app/core/logging.py` imports `JsonFormatter` from
  `pythonjsonlogger.json` with a fallback to `pythonjsonlogger.jsonlogger`, so the test suite
  collects and runs across both python-json-logger 3.x (pinned) and 2.x.

### Quality
- Data layer: 42 tests passing in isolation (92.53% coverage on `app/database` +
  `app/repositories`). Full project gate green at Phase 2 close: 327 tests passing, 90.71%
  project-wide coverage, ruff clean on `app` + `tests`, and `mypy --strict` clean across all 80
  `app` source files. Gate executed in `.venv` (Python 3.12.10) with the pinned toolchain.

## [Stabilization] 2026-05-31 — Build repair and cross-layer test coverage

This pass reconciled the codebase (which contained substantial ahead-of-schedule
implementation across later phases) with a runnable, verified state.

### Fixed
- Duplicate `logs` table definition: removed the stale `app/database/models/log.py`
  (`Log`) that collided in SQLAlchemy metadata with the canonical
  `app/database/models/log_entry.py` (`LogEntry`); fixed the models package exports.
  The test suite could not be collected before this fix.
- Repository error translation: `BaseRepository.create`/`update`/`delete` now translate the
  `DatabaseError` raised by the transactional session context into `RepositoryError`, so foreign-key
  and constraint violations surface as the documented repository-level error (Req 2.5).
- Provider protocol conformance: `_BaseHttpProvider` now declares `publish`/`fetch_metrics`, so
  `get_social_provider` type-checks as returning a `SocialProvider`.
- Typing: `PublishService._provider_factory` typed as `Callable[..., SocialProvider]`; publish
  worker `_coro` typed as `Coroutine[...]` for `asyncio.run`.

### Changed
- ruff config: added `app/ui/*` per-file ignore for `N802` (Qt event-handler overrides must keep
  framework camelCase names).
- mypy config: scoped `app.ui.*` override relaxing `warn_unused_ignores` and `disallow_subclassing_any`
  only (PySide6/pyqtgraph stubs are incomplete); the rest of strict mode still applies to UI code.
- pytest config: set `asyncio_default_fixture_loop_scope = "function"` to silence the deprecation
  warning and pin loop-scope behavior.

### Added (tests)
- `test_retry.py`, `test_rate_limiter.py`, `test_credential_vault.py`: backoff bound, per-source
  1 req/s rate-limit bound, and credential confidentiality (Properties 2, 10).
- `test_ai_provider.py`: JSON parsing/fence stripping, OpenAI adapter with a fake client, registry
  resolution and fallback chain.
- `test_analytics_service.py`: fetch/upsert, credential-skip, per-post failure tolerance, retention
  prune, summary/breakdown aggregation, and CSV export.
- `test_publish_service.py`: state-machine transitions, publish_now success/failure/retry-budget,
  scheduling, retry_failed, run_due_jobs, multi-account listing (Property 9).
- `test_social_provider.py`: factory resolution and HTTP-mocked publish/metrics for YouTube,
  Facebook, TikTok, Instagram, and X, plus error wrapping.
- `test_updater.py`: semantic-version comparison, checksum verification, and the full
  check→download→verify→replace→restart flow with mocked downloads.
- `test_base_worker.py`, `test_workers.py`: QThread+asyncio bridge signals/cancellation, publish
  worker coroutines, and the analytics scheduler.
- `test_ui_widgets.py`, `test_ui_pages.py`: toast/spinner/skeleton/sidebar/status-bar/charts,
  theme controller, navigation, base-page lazy loading, and the analytics/publisher/dashboard pages.

### Quality
- 305 tests passing (unit + integration), total coverage 89.97% (Req 17.3 ≥80% met),
  ruff clean on `app` + `tests`, mypy --strict clean on `app`. Gate run in `.venv` (Python 3.12.10).

## [Phase 3] 2026-05-31 — Desktop UI Framework

### Added
- Reusable UI widgets (`app/ui/widgets/`) — Req 3.5, 3.6:
  - `spinner.py`: `Spinner`, an indeterminate, theme-colored loading spinner that animates only
    while visible (timer paused on hide).
  - `toast.py`: `Toast` + `ToastManager` + `ToastLevel` (success/error/warning/info) — transient,
    top-right stacked notifications that auto-dismiss after a configurable duration and dismiss on
    click, styling themselves purely via object-name driven QSS.
  - `skeleton.py`: `SkeletonLoader`, an animated per-page placeholder shimmer for loading states.
- `app/ui/widgets/sidebar.py`: collapsible `Sidebar` (expanded ~240px / collapsed ~60px) with one
  checkable button per navigation item, a collapse toggle, a theme toggle, and a version footer;
  emits `navigation_requested(int)`, `collapsed_changed(bool)`, and `theme_toggle_requested`
  (Req 3.1, 3.2).
- `app/ui/widgets/status_bar.py`: `StatusBar` showing DB status, last crawl time, and queue count
  via typed setter slots so background workers can drive it through signals (Req 3.7).
- `app/ui/windows/navigation.py`: `NavItem` dataclass and the canonical, ordered `NAV_ITEMS` tuple
  (Dashboard, News Feed, Video Queue, Renderer, Publisher, Analytics, Settings, Logs) — the single
  source of truth keeping sidebar buttons, stack indices, and Ctrl+1..8 shortcuts in lockstep using
  system-font glyphs only (Req 3.2, 3.8, 3.9).
- `app/ui/main_window.py`: `MainWindow` composing the collapsible `Sidebar`, a `QStackedWidget`
  with one page per `NAV_ITEMS` entry, and the custom `StatusBar`.
  - `navigate_to(index)` switches the stack and keeps the sidebar selection in sync without
    re-emitting navigation; sidebar clicks and Ctrl+1..8 shortcuts both route through it (Req 3.3, 3.8).
  - Theme toggling delegates to the injected `ThemeController` so the preference is persisted (Req 3.4).
  - Typed status-bar setters (`set_db_status`, `set_last_crawl`, `set_queue_count`) for worker signals.
- `app/ui/pages/base_page.py`: `BasePage` contract with cheap construction and a one-time
  `on_first_show` data load triggered on first display (`reload()` re-arms it), implementing lazy
  page loading (Req 15.7); placeholder/feature pages are mounted per nav item, with Analytics and
  Publisher pages injectable for later service wiring.
- `tests/unit/test_ui_widgets.py` (48 pytest-qt tests): nav-item invariants, toast level→object-name
  mapping, dismiss-once semantics, manager stacking/cap/auto-dismiss timing, spinner start/stop +
  show/hide, skeleton animation, sidebar collapse/expand and item→index mapping, and status-bar setters.
- `tests/unit/test_main_window.py` (9 pytest-qt tests): crash-free startup, navigation, out-of-range
  guards, sidebar-driven navigation, theme toggle + persistence, shortcut registration and activation,
  status-bar forwarding, and page lookup by key.

### Fixed
- Pre-existing defects in ahead-of-schedule later-phase code, repaired to keep the project-wide
  completion gate green:
  - `app/services/providers/tts_provider.py`: `FptProvider._headers` referenced an out-of-scope
    `voice_id` (latent `NameError`); `_headers` now takes `voice_id`, `synthesize` passes it through,
    and the ElevenLabs/Vbee/FPT overrides were updated to the new signature.
  - `app/services/providers/imagegen_provider.py`: removed a duplicate `"gun"` entry in the
    banned-terms set.
  - `app/services/render_service.py`: wrapped an over-length template-layer literal.
  - `app/services/visual_service.py`: collapsed a nested `if` into a single condition in the
    asset-cleanup loop.

### Quality
- 390 tests passing, full-suite project-wide coverage 81.16% (≥80%); `app/ui` covered 86.36% in
  isolation with Phase 3 modules at 96–100% (widgets and `navigation` 100%, `main_window` 99%,
  `base_page` 96%). ruff clean on `app` + `tests`, mypy --strict clean across all 93 `app` source
  files. Gate run in `.venv` (Python 3.12.10) with the pinned toolchain.

## [Phase 4] 2026-05-31 — News Crawler

### Added
- `app/services/rate_limiter.py`: `TokenBucket` + `RateLimiter` — a per-source
  token bucket enforcing a maximum of one request per second per source
  (configurable, default `MAX_REQUESTS_PER_SECOND_PER_SOURCE = 1.0`), with buckets
  created lazily per source key and an injectable monotonic clock/async sleep for
  deterministic tests (Req 4.5, Correctness Property 2).
- `app/services/retry.py`: `compute_backoff` + `retry_async` — a reusable async
  exponential-backoff retry decorator (default 3 attempts, `factor=2.0`, clamped to
  `max_delay`, optional jitter) that re-raises the final exception once the budget
  is exhausted, with an injectable sleep for tests (Req 4.6).
- `app/services/crawler_service.py`: `CrawlerService` using `feedparser` over
  `httpx`, with `compute_url_hash`/`compute_title_hash` (SHA-256 of the normalized
  URL and the first 100 title characters) for duplicate detection, `DEFAULT_SOURCES`
  for the shipped Vietnamese (VnExpress, Dân Trí, Thanh Niên, Tuổi Trẻ, Vietnamnet)
  and international (Reuters, BBC, AP News) RSS feeds, idempotent
  `seed_default_sources`, and `crawl_source`/`crawl_active_sources` that fetch
  (rate-limited + retried), parse, dedupe, persist new articles with `status=NEW`,
  and emit per-article progress while isolating per-entry and per-source failures
  (Req 4.1, 4.4, 4.7). Feed I/O is isolated behind an injectable `FeedFetcher`
  port and persistence behind `ArticleStore`/`SourceStore` Protocols.
- `app/workers/crawl_worker.py`: `ManualCrawlWorker(QThread)` running a crawl off
  the UI thread and emitting `progress(parsed, total)` / `finished_ok(created)` /
  `error(str)` (Req 4.3, 4.7), and `CrawlScheduler` driving a periodic crawl every
  N minutes (default 15) via an APScheduler `BackgroundScheduler` + `IntervalTrigger`
  with `start()`/`stop()` lifecycle (Req 4.2).
- News Feed page wiring (`app/ui/pages/news_feed.py`): "Crawl Now" spawns a
  `ManualCrawlWorker`, reflects per-article progress in real time, and refreshes the
  article table on completion — wiring crawl results to the page (Req 4.3, 4.7).
- `tests/unit/test_rate_limiter.py` (7), `tests/unit/test_retry.py` (9),
  `tests/unit/test_crawler_service.py` (18): rate-limit steady-state/burst/per-source
  isolation, backoff growth/clamping and attempt-budget exhaustion, hash stability,
  feed parsing/normalization, duplicate detection, persistence and summary counts,
  idempotent seeding, and failure isolation.
- `tests/unit/test_ingestion_content_workers.py`: crawl worker progress forwarding
  and `CrawlScheduler` start/run/stop wiring.
- `tests/integration/test_crawler_integration.py`: gated (`integration` + `slow` +
  `NEWSFLOW_RUN_INTEGRATION` opt-in) live crawl persisting ≥100 de-duplicated
  articles plus a per-source request-spacing check proving the ~1 req/s bound
  (Req 4.1, 4.5, 17.6); skipped by default.

### Quality
- 463 tests passing (2 gated crawler integration tests skipped), full-suite
  project-wide coverage 91.68% (≥80%); Phase 4 modules `rate_limiter` and `retry`
  at 100%, `crawler_service` 93%, `crawl_worker` 96%. ruff clean on `app` + `tests`,
  mypy --strict clean across all 93 `app` source files. Gate run in `.venv`
  (Python 3.12.10) with the pinned toolchain (incl. APScheduler 3.11.0,
  feedparser 6.0.11, httpx 0.28.1).

## [Phase 5] 2026-05-31 — Article Extraction Engine

### Added
- `app/services/extraction_service.py`: `ExtractionService` plus the full
  extraction pipeline — `create_html_fetcher` (an `httpx.AsyncClient` fetcher
  with a 30-second timeout, realistic User-Agent, and raise-for-status wrapping,
  isolated behind the injectable `HtmlFetcher` port; Req 5.1), `clean_html`
  (BeautifulSoup boilerplate removal of `script`/`style`/`nav`/`footer`/`aside`/
  `header`/... plus class/id-flagged ad/social/comment chrome while preserving
  the body and images; Req 5.2), `TrafilaturaExtractor` (primary strategy
  extracting title, author, publish date, content, lead image, and images;
  Req 5.3), `detect_language` (best-effort `langdetect` with a safe default;
  Req 5.4), `compute_quality_score` (deterministic 0..1 score weighting content
  length, image count, author, and date; Req 5.5), and the `ArticleExtractResult`
  dataclass. Extraction tunables (`DEFAULT_QUALITY_THRESHOLD` 0.6,
  `MAX_EXTRACTION_RETRIES` 3, `MIN_CONTENT_LENGTH` 300, `MIN_TITLE_LENGTH` 10)
  are sourced from `app/core/constants.py` (Req 1.7, 5.8).
- `NewspaperExtractor` fallback (newspaper3k, `name="newspaper3k"`): parses the
  supplied HTML in-memory with a network-free `newspaper.Config` and is triggered
  when the primary result scores below the quality threshold, within a ≤3 attempt
  budget; the best-scoring result meeting the hard minimums (content ≥ 300 chars,
  title ≥ 10 chars) is returned, else `ExtractionError` is raised (Req 5.6, 5.8).
- Image asset persistence: `extract_image_metadata`/`ImageMetadata` parse
  per-`<img>` `width`/`height` and infer the image format from the URL extension
  (no network), and `ExtractionService._persist_assets` writes each image as an
  `article_assets` row with `type="image"`, `origin=AssetOrigin.ARTICLE`, `url`,
  parsed `width`/`height`, and `size_bytes=None` (byte size deferred to the
  Visual stage), lead image first with duplicates collapsed (Req 5.7).
- `tests/unit/test_extraction_service.py` (38 tests): image-URL de-dupe/data-URI
  skipping, quality-score weighting, English/Vietnamese/blank language detection,
  service behavior (primary-on-good-quality, fallback-on-low-quality,
  below-minimum rejection, failing-strategy skip, fetch-failure wrapping, image
  backfill, attempt-budget bound), `clean_html` boilerplate/ad/social removal and
  image retention, the httpx fetcher happy path + HTTP-error wrapping, trafilatura
  and newspaper3k field extraction and empty-body raises, quality-driven fallback
  trigger/skip and real-newspaper recovery, and image-metadata parsing plus asset
  persistence carrying origin/type/dimensions and lead-image-first ordering.
- `tests/integration/test_extraction_integration.py`: gated (`integration` +
  `slow` + `NEWSFLOW_RUN_INTEGRATION` opt-in) live extraction crawling the shipped
  default feeds for real article URLs across sources, then running the production
  pipeline (real `httpx` + trafilatura/newspaper3k) and asserting ≥20 well-formed
  extractions across ≥2 sources with a ≥60% success-ratio tolerance for real-page
  flakiness (Req 5.1, 17.6); skipped by default.

### Quality
- 574 tests passing (3 gated integration tests skipped — 2 crawler + 1
  extraction), full-suite project-wide coverage 91.29% (≥80%); Phase 5 module
  `extraction_service` 94%. ruff clean on `app` + `tests`, mypy --strict clean
  across all 105 `app` source files. Gate run in `.venv` (Python 3.12.10) with
  the pinned toolchain (incl. trafilatura, newspaper3k, beautifulsoup4 + lxml,
  langdetect, httpx 0.28.1).

## [Phase 6] 2026-05-31 — Viral Scoring AI

### Added
- `app/services/providers/ai_provider.py`: the shared AI provider abstraction
  consumed by both the ingestion (viral scoring) and content-generation (script)
  streams — Req 6.2:
  - `AIProvider`, a `@runtime_checkable` `Protocol` whose single
    `async complete_json(system, user, schema: type[SchemaT]) -> SchemaT` method
    mirrors the design's provider contract; `schema` is a Pydantic model type and
    the result is a validated instance of it.
  - `parse_into_schema`, which validates a raw model response into the target
    Pydantic model and tolerates Markdown code-fence wrapping (```json … ```),
    raising `AIProviderError` on invalid JSON or schema mismatch.
  - `OpenAIProvider`, an `AIProvider` backed by OpenAI JSON-mode chat completions
    with an injectable/lazy async client (so unit tests use a fake client and the
    SDK import stays optional) and uniform `AIProviderError` wrapping of
    transport/empty/parse failures.
  - `ProviderRegistry`, which registers named providers, keeps a primary-first
    fallback order, resolves by name or primary, and tries each provider in
    order — falling through on `AIProviderError` and re-raising only when all
    fail.
  - `build_default_registry`, which registers `OpenAIProvider` as primary when an
    API key is configured and returns an empty registry otherwise, so callers
    degrade cleanly to rule-based scoring.
- `app/services/viral_scoring_service.py`: `ViralScoringService` plus its
  scoring types — Req 6.1, 6.3, 6.4, 6.5:
  - `ViralResult` (Pydantic): `score` 0–100, `category`, `reason`, `urgency`
    0–10, and `keywords` — the exact JSON shape requested from the AI provider.
  - `ArticleScoreInput`: `title`, `summary`, and optional `category_hint`.
  - `detect_category`: keyword-driven classification into the nine `NewsCategory`
    values with bilingual (English + Vietnamese) hints, defaulting to `OTHER`.
  - `RuleBasedScorer`: the deterministic fallback combining per-category base
    scores (`CATEGORY_BASE_SCORES`) with a 0–10 urgency bonus, clamped to
    `[0, 100]`.
  - `ViralScoringService.score`: prefers the injected AI provider and never
    raises on provider failure — it catches/logs `AIProviderError` (and any
    unexpected error) and falls back to rule-based scoring; scores by rules only
    when no provider is injected.
  - `ViralScoringService.resolve_status`: partitions a scored article into
    exactly one of `APPROVED_FOR_RENDER` (`score >= threshold`) or
    `LOW_VIRAL_SCORE` (Correctness Property 4).
  - `threshold`/`set_threshold`: the approval threshold (default
    `DEFAULT_VIRAL_THRESHOLD = 60`) is adjustable at runtime with `[0, 100]`
    validation, backing the Settings control (Req 6.5).
- `tests/unit/test_ai_provider.py` (17) and `tests/unit/test_viral_scoring_service.py`
  (12): JSON parse/fence-strip and error raising, the OpenAI adapter against a
  fake client, registry resolution + fallback chain, category/urgency detection
  over sample titles, rule-based scoring and clamping, AI-success/AI-failure
  fallback and rule-only paths, threshold partitioning at the boundary
  (Property 4), and `set_threshold` validation.

### Quality
- Full project gate green at Phase 6 close: **674 tests passing, 3 skipped**
  (2 gated crawler + 1 gated extraction integration tests), full-suite
  project-wide coverage **87.60%** (≥80%); Phase 6 modules `viral_scoring_service`
  **99%** and `providers/ai_provider` **92%**. ruff clean on `app` + `tests`, and
  `mypy --strict` clean across all 119 `app` source files. The two pre-existing
  later-phase UI defects flagged for this gate were already resolved on disk and
  re-verified: the unused `# noqa: B008` directives are gone from
  `app/ui/pages/news_feed_model.py` (RUF100), and `app/ui/pages/video_queue_model.py`
  accesses `QStyleOptionViewItem` fields through the `_StyledOption` Protocol +
  `_opt()` cast (the established `app.ui.*` pattern for PySide6 stub gaps), so no
  strict-mode relaxation leaks beyond `app.ui.*`. Gate executed in `.venv`
  (Python 3.12.10) with the pinned toolchain (incl. openai 1.58.1).

## [Phase 7] 2026-05-31 — Fact Check Engine

### Added
- `app/services/factcheck_service.py`: the Phase 7 fact-check stage and its
  lightweight, model-free similarity primitives — Req 7.1–7.5:
  - `title_similarity`: a 0..1 `difflib.SequenceMatcher` ratio over lower-cased,
    stripped titles (Req 7.1).
  - `tfidf_cosine`: a stdlib-only TF-IDF cosine (two-document corpus, `math`-based
    IDF weighting, cosine of weighted term-frequency vectors) with no
    scikit-learn / model download, returning `0.0` for empty input (Req 7.1, 15.2).
  - `content_similarity`: the average of a quick `difflib` ratio and the TF-IDF
    cosine, clamped to `[0, 1]` (Req 7.1).
  - `extract_numbers`: regex extraction of key figures with thousands separators
    and trailing dots normalized (`"1,000" -> "1000"`) for cross-source
    comparison (Req 7.3).
  - `extract_entities`: a regex capitalization heuristic (Capitalized word runs,
    including the Vietnamese À–Ỹ range) surfacing candidate named entities
    without spaCy or a model (Req 7.3).
  - `FactCheckResult`: the outcome dataclass (`status`, `confirming_sources`,
    `matched_titles`, `contradiction`).
  - `SimilarArticleStore` / `ArticleStatusStore`: narrow `Protocol` ports for the
    DB read (recent title/content pairs) and the status write
    (`update(id_, **values)`), satisfied by `ArticleRepository` and unit-tested
    with simple fakes (Req 17.4).
  - `FactCheckService.check`: collects confirming sources from the local DB and
    from Google News RSS, votes the count into a `FactCheckStatus`, and persists
    the voted status onto the article row when an `article_id` is supplied
    (Req 7.2, 7.4, 7.5).
  - `FactCheckService.build_query`: a URL-encoded Google News query built from the
    longest salient (>=4 char) title terms (Req 7.2).
  - `FactCheckService._vote`: the confirmation-count rule — `VERIFIED` for >=3,
    `NEEDS_REVIEW` for 1–2, `MANUAL_REVIEW` for 0 (Req 7.4); external Google News
    search is best-effort and a fetch failure degrades to zero matches rather
    than raising.
  - `FactCheckService._persist_status`: writes `fact_check_status` via the
    `ArticleStatusStore`, raising `FactCheckError` when no store is configured,
    the update fails, or the article id matches no row (Req 7.5).
- `tests/unit/test_factcheck_service.py` (16): title/content/TF-IDF similarity
  ranges and empty-doc zero, number normalization and entity capitalization runs,
  salient-term URL-encoded query building, the three voting outcomes, Google News
  RSS entries counting as confirming sources, graceful tolerance of a Google News
  fetch failure, status persistence (verified + manual-review), the compute-only
  (no article id) path, and the two persistence error cases (no store / unknown
  article).
- `tests/integration/test_factcheck_integration.py`: gated (`integration` +
  `slow` + `NEWSFLOW_RUN_INTEGRATION` opt-in) test that crawls the shipped RSS
  sources into a temp DB, fact-checks a 10-article sample against the local DB +
  live Google News RSS search, asserts every outcome is a valid voted status, and
  verifies the status was persisted onto each article row (Req 7.2, 7.4, 7.5,
  17.6); skipped by default.

### Quality
- Full project gate green at Phase 7 close: **714 tests passing, 4 skipped**
  (2 gated crawler + 1 gated extraction + the new 1 gated fact-check integration
  tests), full-suite project-wide coverage **87.48%** (≥80%); Phase 7 module
  `factcheck_service` **96%**. ruff clean on `app` + `tests`, and `mypy --strict`
  clean across all **123** `app` source files. The pre-existing later-phase UI
  issues flagged for this gate were already resolved on disk and re-verified:
  `app/ui/main_window.py` imports and wires the real `PostComposerPage` from
  `app/ui/pages/composer.py` (the intended `"composer"` nav destination), so no
  F821; `composer.py` carries no unused `Qt` import, so no F401; and
  `news_feed_model.py` / `video_queue_model.py` keep the established `app.ui.*`
  conventions (no stale `# noqa` → no RUF100; `QStyleOptionViewItem` access via
  the `_StyledOption` Protocol + `_opt()` cast → `mypy --strict` clean without
  weakening strict mode beyond the existing `app.ui.*` override scope). Gate
  executed in `.venv` (Python 3.12.10) with the pinned toolchain. Phase 7 adds no
  new runtime dependency (it reuses `feedparser`/`httpx` from Phase 4 and the
  standard library).

## [Phase 8] 2026-05-31 — Script Generator

### Added
- `app/services/script_service.py`: the Phase 8 content-generation stage —
  Req 8.1–8.7, Correctness Property 5:
  - `AIProvider`, a `@runtime_checkable` structural `Protocol`
    (`async complete_json(system, user, schema) -> schema`) structurally
    identical to the Phase 6 provider contract, so the OpenAI-backed provider is
    reused and unit tests mock a fake provider (no network, Req 17.4).
  - `ArticleLike` and `ScriptStore` ports so the service depends on shapes, not
    the ORM model or a concrete repository.
  - `ScriptDraft` (pydantic), the creative fields the AI returns per variant
    (hook, body, ending, title, caption, hashtags, keywords).
  - `ScriptResult` (pydantic), the fully validated, persistence-ready variant
    (Req 8.6): `<=60`-char title, 10-15 hashtags each normalized to a leading
    `#`, preserved `language`, computed `word_count`/`estimated_duration`, and a
    1-based `version` for A/B testing, with a `narration` property.
  - `tokenize_words` + `max_consecutive_verbatim`, a rolling
    longest-common-contiguous-run DP over word tokens implementing the verbatim
    guard — no shipped variant copies more than `MAX_VERBATIM_WORDS` (10)
    consecutive source words (Property 5, Req 8.2).
  - `ScriptService.generate`, producing at least `n` (default 3) distinct-hook,
    schema-valid, in-range variants per `ScriptDuration` preset, regenerating
    (up to 5 attempts) on schema/duplicate/verbatim/word-count violations, and
    persisting the batch through the `ScriptStore` **only after** all variants
    succeed; any AI failure is wrapped as `ScriptError` and persists nothing
    (Req 8.1, 8.3, 8.4, 8.5, 8.7).
- `tests/unit/test_script_service.py` (27 tests) and
  `tests/fixtures/fake_content_providers.py`: verbatim-guard tokenization /
  longest-run / 10-vs-11 boundary / service regeneration, `>=3` distinct variants
  per duration with in-range word counts, title/hashtag/language constraints and
  the `en` default, all-or-nothing persistence and AI-failure handling, and
  `ScriptResult` schema validation (hashtag count/normalization, title length,
  version bound).

### Changed
- `tests/unit/test_main_window.py` / `tests/unit/test_ui_widgets.py`: realigned
  the navigation tests with the expanded sidebar — the lazy-load test now derives
  the Settings page index from `NAV_ITEMS` (reorder-robust) and the nav-items
  test asserts unique, contiguous indices covering the expected destinations
  rather than a hardcoded count, so the added Composer/Accounts/Theme pages don't
  break the shell tests.

### Quality
- Full project gate green at Phase 8 close: **763 tests passing, 4 skipped**
  (2 gated crawler + 1 gated extraction + 1 gated fact-check integration tests),
  full-suite project-wide coverage **88%** (≥80%); Phase 8 module
  `script_service` **92%**. ruff clean on `app` + `tests`, and `mypy --strict`
  clean across all **125** `app` source files. Gate executed in `.venv`
  (Python 3.12.10) with the pinned toolchain. Phase 8 adds no new runtime
  dependency (it reuses the Phase 6 AI provider abstraction plus pydantic and the
  standard library).

## [Phase 9] 2026-05-31 — Voice Generator

### Added
- `app/services/providers/tts_provider.py`: the Phase 9 TTS provider abstraction
  — Req 9.1:
  - `VoiceInfo`, a frozen dataclass describing a selectable voice (`voice_id`,
    `name`, `language`).
  - `TTSProvider`, a `@runtime_checkable` structural `Protocol`
    (`name`, `async synthesize(text, voice_id) -> bytes`, `list_voices()`), so
    the registry and tests depend on a shape rather than a base class.
  - `_HttpTTSProvider`, a shared HTTP base that validates the API key, holds an
    injectable `httpx.AsyncClient` (driven by `MockTransport` in tests), rejects
    empty text, and wraps every `httpx.HTTPError` as `TTSProviderError`; with the
    concrete `ElevenLabsProvider`, `VbeeProvider`, and `FptProvider` adapters
    overriding endpoint/headers/body for their APIs.
  - `TTSRegistry`, which registers providers by `name`, keeps a configurable
    fallback `order` (`set_priority` reorders known names and appends omitted
    ones), and `synthesize` returns `(provider_name, audio_bytes)` from the first
    provider that succeeds, falling through on `TTSProviderError` and re-raising
    the last failure when all fail.
- `app/services/audio_cache.py`: `AudioCache`, a dependency-free,
  content-addressed filesystem cache — Req 9.3, Correctness Property 6:
  `compute_key` is `sha256(text + "\x00" + voice_id)` (the NUL separator avoids
  field-boundary collisions), `path_for` is a pure path mapping, `has`/`get`
  give hit/miss by file existence, and `put` writes idempotently (creating the
  cache dir on demand).
- `app/services/voice_service.py`: `VoiceService` plus its supporting types —
  Req 9.2, 9.4, 9.5, 9.6, Property 6:
  - `compute_text_hash` delegating to `AudioCache.compute_key`, the `VoiceResult`
    outcome dataclass, and the `AudioNormalizer` / `VoiceStore` ports so FFmpeg
    and persistence are injected and mockable.
  - `FfmpegNormalizer`, the production normalizer that shells out to FFmpeg with
    a `loudnorm=I=-14:TP=-1.5:LRA=11` filter at `-ar 44100` / `-b:a 128k` (raw
    audio piped to stdin) and to ffprobe for `format=duration`, checking each
    binary is on `PATH` and wrapping failures as `TTSProviderError`.
  - `VoiceService.generate` (cache lookup → synthesize → normalize → probe →
    record), `preview` (temporary MP3, not cached/recorded), and `generate_batch`
    (sequential, per-item progress callback, per-item failure isolation).
- `app/workers/voice_worker.py`: `BatchVoiceWorker(QThread)` running
  `generate_batch` on a private event loop (`asyncio.run(self._coro())`) and
  emitting `progress(done, total)`, `finished_ok(count)`, and `error(str)`
  (Req 9.5).
- `tests/unit/test_tts_provider.py` (14), `tests/unit/test_audio_cache.py` (9),
  `tests/unit/test_voice_service.py` (19), and the voice-worker slice of
  `tests/unit/test_ingestion_content_workers.py` (3): provider auth/body via
  `httpx.MockTransport`, registry priority/fallthrough/empty/all-fail and
  idempotent registration, deterministic voice-sensitive cache keys with
  collision avoidance and hit/miss/idempotent-put semantics, generate
  writes+records, hash-named MP3 output, identical-request-served-from-cache
  (single provider call, Property 6), stale-row regeneration, preview-no-record,
  batch progress + failure skipping, the exact FFmpeg/ffprobe command lines and
  their error paths, and the worker `_coro`/`run` progress/finished/error
  signals (using the shared `qapp` fixture). A gated real-ffmpeg roundtrip
  integration test runs only when FFmpeg/ffprobe are installed (Req 17.6).

### Quality
- Phase 9 gate green (scoped to the Phase 9 modules and their tests): **52 tests
  passing, 0 failed** across `test_tts_provider.py`, `test_audio_cache.py`,
  `test_voice_service.py`, and the voice-worker slice of
  `test_ingestion_content_workers.py` (the 1 real-ffmpeg roundtrip integration
  test runs only when FFmpeg is present). Scoped coverage **97.29%** (≥80%): per
  module `audio_cache` **100%**, `tts_provider` **97%**, `voice_service` **96%**,
  `voice_worker` **100%**. ruff clean on the Phase 9 source + test files, and
  `mypy --strict` clean on the four Phase 9 source modules.
- Environment caveats (pre-existing, **not Phase 9 defects**): the gate ran on
  **Python 3.11.0** (the active venv; project targets 3.12, and `piper-tts`
  requires < 3.13, so 3.11 is in range); **pytest-qt is declared but not
  installed**, so worker tests use the `qapp` fixture + the direct `_coro`/`run`
  convention rather than `qtbot`; **python-json-logger 2.0.7 is installed vs the
  pinned 3.2.1**, producing 2 out-of-scope `mypy --strict` errors in
  `app/core/logging.py` (handled at runtime by its 3.x→2.x import fallback); and
  a separate pre-existing out-of-scope UI error
  (`app/ui/widgets/status_bar.py:69`, Phase 3) surfaces only in a full-package
  `mypy --strict app` run. Phase 9 adds no new runtime dependency (it reuses
  `httpx` from Phase 4, the standard library, and PySide6).

## [Phase 10] 2026-06-01 — Visual Generator

### Added
- `app/services/providers/imagegen_provider.py` (verified): the AI image
  abstraction — Req 10.2, 10.3:
  - `ImageGenProvider`, a `@runtime_checkable` `Protocol`
    (`name`, `async generate(prompt, size) -> bytes`).
  - `PromptBuilder`, which builds safe vertical-background prompts from an
    article's title/category/keywords, stripping banned/violent terms and
    appending an explicit "no real or identifiable people / non-violent / no
    text / no logos" safety suffix, with an `is_safe` guard.
  - `StabilityImageProvider`, a DALL·E/Stability-style HTTP provider with an
    injectable `httpx.AsyncClient` that posts bearer auth + `accept: image/*` +
    a `9:16` body (`DEFAULT_IMAGE_SIZE = "1080x1920"`), refuses unsafe prompts
    before any request, and wraps `httpx.HTTPError`/missing-key as `VisualError`.
- `tests/unit/test_imagegen_provider.py` (10 tests, **new**): PromptBuilder
  safety/determinism/banned-term stripping/all-unsafe fallback and `is_safe`;
  `StabilityImageProvider` construction, protocol conformance, the 9:16
  authenticated `generate` happy path, custom-size forwarding, unsafe-prompt
  refusal (no HTTP call), and HTTP-error → `VisualError`, driven by
  `httpx.MockTransport`.
- `app/services/visual_service.py` (verified): `VisualService.select` priority
  pipeline (article images → embedded video → AI image → stock fallback) with a
  guaranteed non-empty result (Property 7), `compute_crop_box` centered 9:16
  crop, origin-tracked asset persistence, and 30-day published-asset
  `cleanup_old_assets` — covered by the existing `tests/unit/test_visual_service.py`
  (10 tests).

### Fixed
- `app/services/visual_service.py`: removed two redundant `int(round(...))` casts
  in `compute_crop_box` flagged by ruff `RUF046` (`round()` without `ndigits`
  already returns `int`); behavior is unchanged.

### Quality
- Phase 10 gate green (scoped to the Phase 10 modules and their tests):
  **20 tests passing, 0 failed** across `test_imagegen_provider.py` (10) and
  `test_visual_service.py` (10). Scoped coverage **97.02%** (≥80%): per module
  `imagegen_provider` **95%**, `visual_service` **98%**. ruff clean on the
  Phase 10 source + new test file, and `mypy --strict` clean on the two Phase 10
  source modules.
- Environment caveats (pre-existing, **not Phase 10 defects**): the gate ran on
  **Python 3.11.0** (active venv; project targets 3.12), and **python-json-logger
  2.0.7 is installed vs the pinned 3.2.1**, producing 2 out-of-scope
  `mypy --strict` errors in `app/core/logging.py` (handled at runtime by its
  3.x→2.x import fallback). Phase 10 adds no new runtime dependency (it reuses
  `httpx` from Phase 4 and the standard library).

## [Phase 11] 2026-06-01 — Video Render Engine

### Added (verified)
- `app/services/render_service.py` — the Phase 11 render core (Req 11.1–11.8,
  Property 8):
  - `build_subtitles` timing narration cues proportionally to word-count share so
    subtitles end exactly with the voice; `SubtitleCue` is contiguous and
    non-overlapping (empty text → no cues; non-positive duration → `RenderError`).
  - `RenderTemplate` (Breaking/TikTok/Modern/Fast) each mapped to a distinct
    layer stack, plus `RenderSpec`/`RenderResult`/`CompositionPlan` and
    `build_composition_plan` (ordered layers, timed subtitles, Ken Burns flag,
    conditional watermark, lower-third "source • datetime", voice + optional music
    audio tracks; no-visuals → `RenderError`).
  - `RenderBackend` protocol (`encode`/`grab_frame`/`probe_valid`) so the heavy
    FFmpeg/MoviePy work is injected (real backend lands in Phase 18).
  - `RenderService.render` — encode → ffprobe `probe_valid` → t=2s thumbnail, with
    status transitions via an optional async sink; a failed render is marked
    `FAILED` and never leaves a `DONE` status (Property 8).
- `app/workers/render_worker.py` — `RenderWorker(QThread)` emitting
  `progress`/`finished_ok(output_path)`/`error`, with the heavy encode designed to
  run in a process pool via the backend to contain memory growth (Req 11.6, 11.8).
- `tests/unit/test_render_service.py` (14) + the render-worker slice of
  `tests/unit/test_ingestion_content_workers.py`: subtitle coverage/contiguity,
  per-template plans, watermark drop, no-visuals raise, background-music track, a
  valid render returning `DONE` with output + thumbnail, ffprobe-invalid →
  `FAILED` (never `DONE`), encoder-crash wrapping, and a five-render stability
  check.

### Quality
- Phase 11 gate green (scoped): **24 tests passing, 0 failed**. ruff clean under
  the **pinned** ruff 0.8.4; `mypy --strict` clean on the two Phase 11 source
  modules.
- Environment caveats (pre-existing, **not Phase 11 defects**): the gate ran on
  **Python 3.11.0** (project targets 3.12); the venv's newer **ruff 0.15.15**
  reports `UP042` on the codebase-wide `(str, Enum)` convention (19 enums) which
  the pinned 0.8.4 does not; and **python-json-logger 2.0.7 vs pinned 3.2.1**
  yields 2 out-of-scope `mypy` errors in `app/core/logging.py` (runtime fallback
  keeps the suite green). Phase 11 adds no new runtime dependency (FFmpeg/MoviePy
  are confined to the Phase 18 backend).

## [Phase 12] 2026-06-01 — Thumbnail Generator

### Added (verified)
- `app/services/thumbnail_service.py` — `ThumbnailService.generate_auto`
  composites a video frame + auto-fitted headline (Pillow), produces 2-3 A/B
  variants per video via `TEMPLATE_PRESETS` matching the four video templates,
  exports PNG+JPG at `EXPORT_SIZES` (youtube 1280x720 / tiktok 1080x1920), and
  persists each thumbnail via `ThumbnailStore` (Req 12.1, 12.2, 12.4, 12.5, 12.6).
- `app/ui/dialogs/thumbnail_editor.py` — a `QGraphicsScene` editor with
  draggable/resizable/recolorable text (Req 12.3).
- `tests/unit/test_thumbnail_service.py`, `tests/unit/test_thumbnail_editor.py`.

### Quality
- Phase 12 tests passing (within the 74-test Phase 12-14 batch); ruff clean under
  pinned 0.8.4; `mypy --strict` clean on the Phase 12 modules. Environment caveats
  (Python 3.11 vs 3.12, ruff 0.15.15 `UP042`, python-json-logger 2.0.7 vs 3.2.1)
  are pre-existing, not Phase 12 defects.

## [Phase 13] 2026-06-01 — Auto Publisher

### Added (verified)
- `app/services/credential_vault.py` — Fernet encrypt/decrypt of credentials at
  rest (Req 13.7, Property 10).
- `app/services/providers/social_provider.py` — the `SocialProvider` protocol +
  YouTube/Facebook/TikTok/Instagram/X providers (Req 13.1).
- `app/services/publish_service.py` — the `pending→in_progress→published|failed|
  scheduled` state machine (`can_transition`/`assert_transition`) and
  `PublishService` (`publish_now`, `schedule_publish`, `retry_failed` max 3,
  multi-account, post id+URL recording) — Req 13.2-13.6, 13.8, Property 9.
- `tests/unit/test_credential_vault.py`, `test_social_provider.py`,
  `test_publish_service.py`.

### Quality
- Phase 13 tests passing (within the 74-test Phase 12-14 batch); ruff clean under
  pinned 0.8.4; `mypy --strict` clean on the Phase 13 modules. Live platform calls
  are mocked. Environment caveats as above are pre-existing, not Phase 13 defects.

## [Phase 14] 2026-06-01 — Analytics

### Added (verified)
- `app/services/analytics_service.py` — `AnalyticsService.fetch_all` (background,
  every 6h) upserts per-post views/likes/comments/shares/watch-time/revenue,
  aggregates `SummaryStats` + `PlatformBreakdown`, prunes >90-day data, and
  exports CSV (Req 14.1-14.5).
- `app/workers/analytics_worker.py` — the 6-hour background fetch worker.
- Analytics dashboard widgets (summary cards, 30-day line, top-10 bar, platform
  pie, sortable/filterable table) in `app/ui`.
- `tests/unit/test_analytics_service.py` + UI chart/page render tests.

### Quality
- Phase 14 tests passing (within the 74-test Phase 12-14 batch); ruff clean under
  pinned 0.8.4; `mypy --strict` clean on the Phase 14 service. Metric fetches are
  mocked; charts assert render-without-crash. Environment caveats as above are
  pre-existing, not Phase 14 defects.

## [Phase 15] 2026-06-01 — Optimization & Performance

### Added (verified)
- `PERFORMANCE_REPORT.md` — the optimization approach + Req 15 target table
  (Req 15.8).
- Consolidated optimizations in their owning modules: DB indexes on hot columns +
  WAL/FK pragma (Req 15.5), lazy page loading via `BasePage.on_first_show`
  (Req 15.7), virtual scrolling for large lists (Req 15.6), async rate-limited
  crawl with dedupe (Req 15.3), process-pool render isolating memory per encode
  (Req 15.4, five-render stability verified in Phase 11), and the hash-based
  audio cache.

### Quality
- The relevant correctness/stability tests pass (crawler rate bound, render
  stability, query-by-index). Numeric end-to-end benchmarks (idle RAM, cold start,
  parse/render times, query ms, scroll FPS) require a Python 3.12 + FFmpeg + GUI
  environment and are deferred per the report's measurement note. No new runtime
  dependency.

## [Phase 16] 2026-06-01 — Packaging & Release

### Added (verified)
- `scripts/build.py` — `--platform`/`--version`/`--sign` CLI with `parse_version`/
  `bump_version` (semver), `run_tests` (release gate), `build_pyinstaller`,
  `compute_sha256`/`write_checksum_file`, `package_portable_zip`,
  `collect_artifacts` (Req 16.1-16.5, 16.7).
- `app/services/updater.py` — `AutoUpdater` (check → download → verify checksum →
  replace → restart), `ReleaseInfo`, `is_newer`, `sha256_file` (Req 16.6).
- `RELEASE_READY.md` — build/requirements/limitations/install guide.
- `tests/unit/test_build.py` (14), `tests/unit/test_updater.py`.

### Quality
- `test_build.py`: 14 passed; `test_updater.py` passing; ruff clean under pinned
  0.8.4; `mypy --strict` clean on the Phase 16 modules. Real artifact production
  needs the target-OS toolchain + signing cert; builds/downloads are mocked.
  Environment caveats as above are pre-existing, not Phase 16 defects.

## [Phase 17] 2026-06-01 — Multi-Model AI Providers

### Added
- `app/services/providers/ai_provider.py`: three new adapters conforming to the
  shared `AIProvider` protocol — Req 18.1–18.7:
  - `GeminiProvider` (Google `google-genai`, JSON response mode; reads `.text`,
    validates via `parse_into_schema`; injected/lazy client; `AIProviderError` on
    failure).
  - `ClaudeProvider` (Anthropic Messages API with a JSON-only system instruction;
    reads `content[0].text`; configurable `max_tokens`).
  - `OpenAICompatibleProvider` (subclass of `OpenAIProvider` accepting `base_url`
    and an optional key, covering OpenRouter and keyless Ollama).
  - `AIConfigLike` structural protocol + `build_ai_registry(ai_config, *, active,
    priority, temperature, client_factories)` that registers every configured
    provider, orders active-first then by priority, and returns a
    `ProviderRegistry` (empty when none configured); `_order_providers` and the
    `_extract_text_attr` / `_extract_block_text` response extractors.
- `AIConfig` extended (`app/core/config.py`) with `gemini_*`, `claude_*`,
  `openrouter_*`, `ollama_*`, and a `priority` list; `.env.example` documents all
  of them.
- `pyproject.toml`: `google-genai`/`anthropic` runtime deps (lazy imported) and
  `google.*`/`anthropic.*` mypy ignore-missing-imports overrides.
- `tests/unit/test_ai_providers_multi.py` (20): adapter parse/empty/transport-error
  paths and registry registration / active-primary ordering / fallthrough on
  first-provider failure (Correctness Property 12).

### Quality
- New tests **20 passed** (+ existing `test_ai_provider.py` 17); full unit suite
  **977 passed, 1 skipped** (gated MoviePy render integration). ruff clean on the
  Phase-17 files; `mypy --strict` clean on `ai_provider.py` + `config.py` (the
  only residual errors are the pre-existing `app/core/logging.py` python-json-logger
  stub issues, out of scope). Verified on the active Python 3.11 venv.

## [Phase 18] 2026-06-01 — Real Render Backend (MoviePy/FFmpeg)

### Added
- `app/services/render_backend.py`: `MoviePyRenderBackend` implementing the
  `RenderBackend` protocol — Req 20.2, 20.3:
  - `encode` composes a 9:16 `CompositeVideoClip` (background sized to fill, Ken
    Burns zoom on stills, subtitle `TextClip`s timed from the plan, optional
    watermark, lower-third, audio mix of voice + optional music) and writes
    H.264/AAC via FFmpeg off the event loop.
  - `grab_frame` extracts a thumbnail at t=2s; `probe_valid` runs `ffprobe` and
    requires a real video stream (empty/missing file is invalid).
  - `parse_resolution`, `ClipBuildSpec`, and the pure `describe_clip_build` helper
    (output dims, duration = end of last cue with a 1.0s floor, layer presence)
    keep unit tests encoding-free; `BackgroundProvider` alias.
- `tests/unit/test_render_backend.py` (10, 1 gated): resolution parsing, clip-build
  planning, `probe_valid` edge cases, and a gated real-render roundtrip.

### Quality
- Render backend tests **9 passed, 1 skipped** (gated real-render integration).
  ruff clean; `mypy --strict` clean on `render_backend.py`. Imports from
  `moviepy.editor` to match the pinned `moviepy==1.0.3`.

## [Phase 19] 2026-06-01 — Content-to-Video Pipeline

### Added
- `app/services/video_pipeline_service.py`: `VideoPipelineService.run(video_id, *,
  resolution, progress)` orchestrating voice → visuals → render for a draft video
  — Req 20.1, 20.4–20.7:
  - Records stage transitions (`GENERATING_VOICE` → `COLLECTING_ASSETS` →
    `RENDERING` → `DONE`) through the video store and notifies a progress callback.
  - Reuses an existing voice track, else synthesizes via `VoiceService`, else
    falls back to a word-count estimated duration; gathers visuals from article
    assets (local paths preferred) or the article `images` list; assembles a
    `RenderSpec` and calls `RenderService.render`.
  - Any stage failure marks the video `FAILED`, never `DONE` (Correctness
    Property 14); `VideoPipelineStore` port + `PipelineProgress` type.
- `app/bootstrap.py`: `_wire_content_video_services` builds the
  `MoviePyRenderBackend` + `RenderService` + `VideoPipelineService` and attaches
  the render service to the Video Studio (in-place render via the existing
  `RenderWorker`, process-pool encode per Req 11.8). Veo/Kling/Runway stay
  placeholders (Req 20.6).
- `tests/unit/test_video_pipeline_service.py` (8): stage ordering + progress, spec
  assembly, voice reuse, no-voice estimate, missing-video / no-visuals / render
  failure all marking FAILED (Property 14), and article-image fallback.

### Quality
- Pipeline tests **8 passed**; bootstrap + main_window **20 passed**. ruff clean;
  `mypy --strict` clean on `video_pipeline_service.py`.

## [Phase 20] 2026-06-01 — Content Studio UI & Wiring

### Added
- `app/services/content_studio_service.py`: `ContentStudioService` —
  `list_eligible_articles` (EXTRACTED / APPROVED_FOR_RENDER, de-duplicated),
  `generate_scripts` (resolves the chosen provider from the multi-model
  `ProviderRegistry`, runs `ScriptService`), `fetch_visuals` (via `VisualService`),
  and `create_draft` (resolves the persisted script id from the chosen variant
  version and persists a draft `Video`) — Req 19.1, 19.2, 19.4, 19.5; with
  `EligibleArticle` / `ScriptVariant` DTOs and typed article/script/video ports.
- `app/ui/pages/content_studio.py`: `ContentStudioPage` — three columns (article
  picker + search, script panel with length + provider/model + variant list, asset
  panel with fetch visuals + origin badges + template + "Create video draft");
  generation on background `AsyncWorker`s, errors via toasts, `draft_created(int)`
  signal — Req 19.2, 19.3, 19.4, 19.6.
- Navigation split (Req 19.7): added the `content_studio` item ("Content Studio" /
  "Studio nội dung") and relabeled `composer` to "Composer" / "Soạn bài đăng" (the
  legacy social composer page is retained, only renamed). Updated
  `app/ui/windows/navigation.py`, `app/ui/widgets/sidebar.py` (nav icon),
  `app/ui/main_window.py` (page factory), and both `app/locales/en.json` /
  `app/locales/vi.json` (relabel + new `content_studio.*` block).
- `app/bootstrap.py`: `_wire_content_video_services` constructs and wires the AI
  registry, `VisualService`, the render backend + service, the pipeline, and the
  Content Studio service; `wire_pages` attaches the service (with provider names)
  and connects "draft created" → navigate to + refresh the Video Studio queue.
  `AppContext` gained `ai_registry`, `visual_service`, `render_service`,
  `pipeline_service`, and `content_studio_service`.
- `tests/unit/test_content_studio_service.py` (6) and
  `tests/unit/test_content_studio_page.py` (5); `test_ui_widgets.py` nav-keys
  assertion expanded; `test_ui_pages.py` settings fixture extended with the AI /
  auto-content keys.

### Quality
- Content Studio service **6 passed**, page **5 passed**; UI pages **63 passed**;
  bootstrap + main_window **20 passed**. Full unit suite **977 passed, 1 skipped**
  (gated MoviePy render integration). ruff clean on the Phase-20 files;
  `mypy --strict` clean on the service, page, and bootstrap (residual errors are
  the pre-existing `app/core/logging.py` / `app/ui/widgets/status_bar.py`
  environment/stub issues, out of scope).
- The 3 intermittent `test_ai_content_studio_page.py` failures observed once
  during a full run (a separate, concurrently-developed workstream not modified
  here) were confirmed to be a pre-existing full-suite ordering/timing flake: they
  pass in isolation and the full unit suite passed 977/1-skipped on a clean run.

### Feature complete
- Phases 17–20 deliver end-to-end "content → TikTok-style 9:16 video with
  multi-model AI": pick an article in the Content Studio, generate a script with
  OpenAI/Gemini/Claude (with fallback), fetch visuals, create a draft, and render
  an MP4 in the Video Studio.

## [Post-Phase 20] 2026-06-01 — One-touch Generate Video, Open Output, smoke test

### Added
- `app/workers/pipeline_worker.py`: `PipelineWorker` (QThread) driving
  `VideoPipelineService.run` with per-stage progress, completion (output path),
  and error signals — Req 20.4.
- Video Studio: a "Generate Video" toolbar button and `set_pipeline_service` /
  `run_pipeline` / `generate_video` that run the full voice → visuals → render
  pipeline on the selected draft, reflecting stage progress and refreshing the
  queue on completion; plus an "Open Output" button that records the last
  produced file on render/pipeline completion and opens it via
  `QDesktopServices` (guards empty/missing paths) — Req 20.1, 20.7.
- Content Studio: a "Generate Video" button and `generate_video_requested`
  signal that creates the draft and requests the full pipeline run (one-touch);
  `bootstrap` connects it to navigate to the Video Studio and call
  `run_pipeline`.
- `tests/unit/test_app_smoke.py`: a headless (Qt offscreen) end-to-end guard that
  builds the full `AppContext` + `MainWindow`, wires every page, and navigates
  all nav indices against a temp database without crashing.
- New i18n keys (`video_studio.{generate_video,generating,pipeline_stage,
  generate_unavailable,select_to_generate,open_output,no_output,output_missing,
  opened_output}` and `content_studio.generate_video`) in both locales.

### Quality
- Full unit suite: **1022 passed, 1 skipped** (gated MoviePy render integration).
  ruff clean and `mypy --strict` clean on the new/changed modules (the only
  residual errors are the pre-existing `app/core/logging.py` python-json-logger
  stub issues, out of scope). Reconciled duplicate `set_pipeline_service` /
  pipeline-progress definitions and tests introduced by concurrent edits into a
  single coherent implementation routed through `run_pipeline`.

## [Post-Phase 20] 2026-06-01 — Settings UI polish + model dropdowns

### Changed
- Settings page: model selectors (OpenAI/Gemini) are now **non-editable
  dropdowns** — the operator picks from a curated list rather than typing. A
  persisted model not in the list is appended once and selected
  (`_select_combo_text`).
- Settings layout readability: larger card titles (`CardTitle`), left-aligned
  readable field labels (`FieldLabel`), and roomier row spacing replace the tiny
  right-aligned `GroupLabel` rows.
- Theme QSS: inputs (`QLineEdit`/`QComboBox`/`QSpinBox`/`QDoubleSpinBox`) sit on
  the base background with hover/focus borders so they stand out from cards;
  combo boxes gain a visible triangle indicator and a padded, rounded dropdown
  list with comfortable item height.
- Content Studio: the AI provider selector shows friendly labels (e.g. "OpenAI",
  "Gemini") via `AIProviderType.label` while keeping the registry key as data.
- Curated model lists expanded (`OPENAI_MODELS` adds `o3-mini`; `GEMINI_MODELS`
  adds `gemini-1.5-flash`).

### Quality
- `test_ui_pages.py` extended: model combos are non-editable dropdowns, and an
  unknown persisted model is appended + selected. UI page tests: 71 passed;
  content studio + smoke tests green. ruff clean and `mypy --strict` clean on the
  changed modules (only the pre-existing `app/core/logging.py` stub issue
  remains, out of scope).
