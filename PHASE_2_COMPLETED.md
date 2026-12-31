# Phase 2 Completed — Database Layer

**Completed:** 2026-05-31

## Summary
The typed data layer is in place: SQLAlchemy 2.0 models for every entity, a single Alembic
migration creating all tables and frequently-queried indexes, a generic async `BaseRepository`,
and per-entity repositories with their domain queries. Models and migrations are in sync, and the
repository construction contract (`session_factory`) is published for other streams.

## Files created / changed (full paths)

### Models
- `app/database/models/_enum.py`
- `app/database/models/news_source.py`
- `app/database/models/article.py`
- `app/database/models/article_asset.py`
- `app/database/models/script.py`
- `app/database/models/voice.py`
- `app/database/models/video.py`
- `app/database/models/thumbnail.py`
- `app/database/models/publish_job.py`
- `app/database/models/published_post.py`
- `app/database/models/analytics.py`
- `app/database/models/publish_account.py`
- `app/database/models/log_entry.py`
- `app/database/models/__init__.py`

### Migration
- `app/database/migrations/versions/1d7516f0e844_entity_schema.py`

### Repositories
- `app/repositories/base.py`
- `app/repositories/article_repository.py`
- `app/repositories/news_source_repository.py`
- `app/repositories/publish_job_repository.py`
- `app/repositories/entity_repositories.py`
- `app/repositories/__init__.py`

### Docs & tests
- `docs/CONTRACTS.md`
- `docs/commits/PHASE_2_COMMIT.md`
- `tests/unit/test_models.py`
- `tests/unit/test_repositories.py`
- `tests/unit/test_migrations.py`
- `tests/integration/test_concurrency.py`
- `tests/conftest.py` (added `session_factory` fixture)
- `CHANGELOG.md` (Phase 2 entry)

## Test results
Quality gate re-run and verified at Phase 2 completion (`.venv`, Python 3.12.10):
- Data-layer pytest: **42 passed, 0 failed** (`test_models`, `test_repositories`,
  `test_migrations`, `test_concurrency`)
- Full suite: **327 passed, 0 failed** (the data layer contributes 42; the rest are the
  cross-layer tests that later phases have since landed)
- Coverage (`app/database` + `app/repositories`, data-layer tests in isolation): **92.53%** —
  threshold 80%
- Coverage (full suite, project-wide `app`): **90.71%** — threshold 80%
- ruff `check app tests`: **0 violations**
- mypy `--strict`: **0 errors** — 31 source files for `app/database` + `app/repositories`;
  **0 errors across the full `app` package (80 source files)**

## Requirements satisfied
- Req 2.1 — models + migration for all entities
- Req 2.2 — generic `BaseRepository` + per-entity subclasses
- Req 2.3 — all data access via the ORM (no raw SQL for domain operations)
- Req 2.4 — async sessions for repository operations
- Req 2.5 — FK violations rejected; rolled back without corrupting data
- Req 2.6 — migration upgrade and downgrade verified without data loss
- Req 2.7 — concurrent writes complete without deadlock
- Req 15.5 — indexes on frequently queried columns
- Req 17.1–17.5 — type hints, ruff, mypy --strict, ≥80% coverage, docstrings

## Interface contract published
- `docs/CONTRACTS.md` is the single source of truth. Repositories take
  `session_factory: Callable[[], AsyncSession]`. Domain query names
  (`exists_by_hash`, `list_approved`, `due_jobs`) are stable.

## Known limitations
- The crawler-facing seed of default news sources (Req 4.1) is deferred to Phase 4.
- Repository write paths intentionally open a session per call (per the `session_factory`
  contract); batching/unit-of-work optimizations are deferred to Phase 15.

## Quality gate scope note
- At the time Phase 2 closed, the project also contained ahead-of-schedule implementation from
  later phases (`app/ui/**`, `app/services/**`, `app/workers/**`). The completion quality gate was
  therefore run project-wide and is green: ruff clean on `app` + `tests`, `mypy --strict` clean
  across all 80 `app` source files, and full-suite coverage 90.71% (≥80%). The Phase 2 data-layer
  modules themselves are mypy-strict clean and 92.53% covered when run in isolation.

## Dependencies for next phases
- Phases 4–14 consume these models and repositories via the constructor contract in
  `docs/CONTRACTS.md`, using `SessionManager.session_factory` (or any `Callable[[], AsyncSession]`).

## Environment notes
- Quality gate executed in the project virtual environment `.venv` (Python 3.12.10), which carries
  the pinned toolchain from `pyproject.toml`: ruff 0.8.4, mypy 1.14.0, pytest 8.3.4,
  pytest-cov 6.0.0, python-json-logger 3.2.1.
- `app/core/logging.py` was hardened to import `JsonFormatter` from `pythonjsonlogger.json` with a
  fallback to `pythonjsonlogger.jsonlogger`, so the full pytest session collects and runs across
  both python-json-logger 3.x and 2.x interpreters.
- Migration upgrade/downgrade verified against temporary SQLite databases.
