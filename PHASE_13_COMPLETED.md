# Phase 13 Completed — Auto Publisher

**Completed:** 2026-06-01

## Summary
The publisher posts videos to multiple platforms immediately or on a schedule.
`PublishService` drives `publish_now`, `schedule_publish` (via an APScheduler
port), and `retry_failed` (max 3 attempts), enforcing the publish-job state
machine `pending → in_progress → published | failed | scheduled` with guarded
transitions, supporting multiple accounts per platform, and recording the
resulting post (platform post id + URL). Stored account credentials are
encrypted at rest by a Fernet-based `CredentialVault` and decrypted only when
needed (Req 13.1–13.8, Property 9, Property 10).

## Files (full paths)

### Credential vault + social providers
- `app/services/credential_vault.py` — Fernet encrypt/decrypt of account
  credentials at rest (Req 13.7, Property 10).
- `app/services/providers/social_provider.py` — the `SocialProvider` protocol and
  per-platform implementations for YouTube (Data API v3 + OAuth2), Facebook,
  TikTok, Instagram, and X/Twitter, behind one interface (Req 13.1).

### Publish service
- `app/services/publish_service.py` — `can_transition`/`assert_transition` state
  machine, repository/scheduler ports, and `PublishService` (`publish_now`,
  `schedule_publish`, `retry_failed`, multi-account selection, post recording).

### Tests
- `tests/unit/test_credential_vault.py` — encrypt/decrypt round-trip and
  confidentiality (Property 10).
- `tests/unit/test_social_provider.py` — factory resolution and HTTP-mocked
  publish/metrics for all five platforms, plus error wrapping.
- `tests/unit/test_publish_service.py` — state-machine transitions, publish_now
  success/failure/retry-budget, scheduling, retry_failed, run_due_jobs, and
  multi-account listing (Property 9).

## Test results
Quality gate verified at Phase 13 completion (active interpreter, Python 3.11.0;
project targets 3.12):
- Phase 13 tests: **passing** (part of the 74-test Phase 12-14 batch).
- ruff clean under the **pinned** ruff 0.8.4; `mypy --strict` clean on the
  Phase 13 modules apart from the pre-existing out-of-scope `app/core/logging.py`
  errors.

## Requirements satisfied
- Req 13.1 — publishing to YouTube, Facebook, TikTok, Instagram, and X via their
  APIs behind a single `SocialProvider` protocol.
- Req 13.2 — immediate publishing posts and records the resulting post.
- Req 13.3 — scheduled publishing fires at the scheduled time via the scheduler.
- Req 13.4 — failed publish jobs retry automatically up to 3 times.
- Req 13.5 — multiple accounts per platform with account selection.
- Req 13.6 — the `pending → in_progress → published | failed | scheduled` state
  machine is enforced (Property 9).
- Req 13.7 — account credentials encrypted at rest (Fernet) and decrypted only
  when needed (Property 10).
- Req 13.8 — the platform post id and URL are recorded on publish.

## Known limitations
- **Live platform calls are mocked in the unit suite** (`httpx.MockTransport`);
  real OAuth/token wiring is supplied via Settings at integration time.
- **Retry budget is fixed at 3**; backoff between retries is handled by the
  scheduler/queue, not a per-call delay here.

## Environment notes
- Active interpreter **Python 3.11.0** vs project target **3.12**; the venv's
  newer **ruff 0.15.15** `UP042` and the **python-json-logger 2.0.7 vs 3.2.1**
  mismatch are pre-existing environment artifacts, not Phase 13 defects.
- Phase 13 reuses `httpx` (Phase 4), `cryptography` (Fernet), and APScheduler.

## Dependencies for next phases
- Phase 14 (Analytics) reads the `published_posts` produced here.
- Phase 11 (video) and Phase 12 (thumbnail) outputs are the publish inputs.
