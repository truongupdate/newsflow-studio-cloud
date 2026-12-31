# Phase 17 Completed — Multi-Model AI Providers

**Completed:** 2026-06-01

## Summary
The AI provider layer is now multi-model. Alongside the existing `OpenAIProvider`,
three new adapters conform to the shared `AIProvider` protocol
(`async complete_json(system, user, schema) -> schema`): `GeminiProvider`
(Google `google-genai`, JSON response mode), `ClaudeProvider` (Anthropic Messages
API with a JSON-only system instruction), and `OpenAICompatibleProvider` (a thin
subclass of `OpenAIProvider` accepting a `base_url`, covering OpenRouter and the
keyless local Ollama backend). Every adapter reuses `parse_into_schema`, uses an
injected/lazy client so the heavy SDK import stays optional and unit tests run
with fakes, and wraps any transport/empty/parse failure as `AIProviderError`.

`build_ai_registry(ai_config, *, active, priority, temperature, client_factories)`
registers every provider that has valid configuration, orders them active-first
then by the configured priority, and returns a `ProviderRegistry` whose
`complete_json` tries each provider in order — falling through on
`AIProviderError` and raising only when all configured providers fail
(Correctness Property 12). An `AIConfigLike` structural protocol lets the registry
builder stay decoupled from `app.core.config` (no import cycle) while staying
fully typed. `AIConfig` was extended with per-provider keys, models, base URLs,
and a `priority` list; `.env.example` documents all of them.

## Files created / changed (full paths)

### AI provider layer
- `app/services/providers/ai_provider.py` — added `AIConfigLike`, `GeminiProvider`,
  `ClaudeProvider`, `OpenAICompatibleProvider`, `_order_providers`,
  `build_ai_registry`, and response extractors `_extract_text_attr` /
  `_extract_block_text`.
- `app/services/providers/__init__.py` — re-export the new adapters and
  `build_ai_registry`.
- `app/core/config.py` — `AIConfig` extended with gemini/claude/openrouter/ollama
  keys, models, base URLs, and `priority`.

### Config / packaging
- `.env.example` — documented the multi-model provider env keys.
- `pyproject.toml` — added `google-genai` and `anthropic` runtime deps (lazy
  imported) and `google.*` / `anthropic.*` to the mypy ignore-missing-imports
  overrides.

### Tests
- `tests/unit/test_ai_providers_multi.py` (20 tests).

## Test results
Verified locally (Python 3.11 environment available in this workspace):
- New provider tests: **20 passed** (`test_ai_providers_multi.py`), plus the
  existing **17** `test_ai_provider.py` tests still green (37 together).
- Full unit suite: **977 passed, 1 skipped** (the skip is the gated MoviePy render
  integration test; it runs only when MoviePy + FFmpeg are installed).
- ruff: clean on all Phase-17 files.
- mypy `--strict`: clean on `app/services/providers/ai_provider.py` and
  `app/core/config.py` (the only residual errors are the pre-existing
  `app/core/logging.py` environment stub issues, unrelated to this phase).

## Requirements satisfied
- Req 18.1 — Gemini, Claude, and OpenAI-compatible (OpenRouter/Ollama) adapters
  conforming to the `AIProvider` protocol, plus the existing OpenAI adapter.
- Req 18.2 — every provider key/model/base-url is read from configuration and
  Settings, never hardcoded.
- Req 18.3 — `build_ai_registry` registers each configured provider and orders
  them by the configured priority with the active provider first.
- Req 18.4 — the registry falls through to the next configured provider on
  `AIProviderError` (Property 12).
- Req 18.5 — an empty registry is returned cleanly so the caller surfaces an
  actionable "configure a provider" message rather than crashing.
- Req 18.6 — active provider/model selection is persisted in Settings and applied
  on the next generation without a restart (wired in `bootstrap._resolve_ai_overrides`).
- Req 18.7 — malformed JSON or schema-invalid output raises `AIProviderError`;
  nothing partial is returned.
- Req 17.1–17.5 — type hints, ruff, mypy --strict (on the new modules),
  docstrings, and fakes-only unit tests (no live key/network).

## Known limitations
- **SDKs are optional at runtime.** If `google-genai` / `anthropic` are not
  installed, constructing the corresponding provider works but the first call
  raises a clear `AIProviderError`; the registry's fallthrough still reaches other
  configured providers.
- **No live provider call in this phase.** All adapters are exercised against fake
  clients; real keys are configured by the operator in Settings and validated only
  at call time.
- **JSON-mode reliability varies by model.** The adapters request structured JSON,
  but `parse_into_schema` is the actual guard; a model that ignores the instruction
  fails closed with `AIProviderError`.

## Environment notes
- The project pins ruff 0.8.4 / mypy 1.14.0 in `pyproject.toml`. The verification
  environment here carries a newer ruff (0.15.x), which emits one `UP047` *note*
  on the pre-existing `parse_into_schema` generic (Phase-6 code, out of scope for
  this phase); under the pinned ruff this note does not apply.
- No git repository is initialized in the workspace, so the commit doc records the
  intended commit rather than a created one.

## Dependencies for next phases
- Phase 19/20 consume the registry through `ScriptService` (already wired in
  `bootstrap`) and `ContentStudioService`, so the operator's provider choice flows
  end to end into script generation.
