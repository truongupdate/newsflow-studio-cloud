# Phase 10 Completed — Visual Generator

**Completed:** 2026-06-01

## Summary
The visual selection/generation stage is in place. `VisualService.select` chooses
visuals for a video following a strict priority pipeline — article images →
article-embedded video → AI-generated image → local stock backgrounds (fallback)
— and the result is always non-empty because the stock fallback is guaranteed
(Correctness Property 7, Req 10.1, 10.6). Selected assets are cropped/resized to
a 9:16 1080x1920 target via `compute_crop_box` (Req 10.3), stored with origin
tracking (article/ai/stock) through an injectable `VisualAssetStore` (Req 10.4),
and a `cleanup_old_assets` job removes assets older than 30 days whose video has
been published (Req 10.5).

AI image generation is behind two ports so the unit suite needs no network or
API key (Req 17.4): the `ImageGenProvider` protocol with a `StabilityImageProvider`
(DALL·E/Stability-style HTTP, injectable `httpx.AsyncClient`, targeting a 9:16
aspect ratio) and a `PromptBuilder` that builds safe prompts from an article's
title/category/keywords — stripping violent/unsafe terms and steering away from
real, identifiable people, with an `is_safe` guard that the provider enforces
before any request (Req 10.2).

## Files created / changed (full paths)

### Image generation provider + prompt builder
- `app/services/providers/imagegen_provider.py` (verified against Req 10.2/10.3)

### Visual selection pipeline + cleanup
- `app/services/visual_service.py` (removed two redundant `int(round(...))` casts
  flagged by ruff `RUF046`; `round()` already returns `int`)

### Tests
- `tests/unit/test_imagegen_provider.py` (10 tests — **new**): PromptBuilder
  safety/determinism/banned-term stripping/all-unsafe fallback and `is_safe`
  true/false; `StabilityImageProvider` construction (missing key → `VisualError`),
  protocol conformance, `generate` posting bearer auth + `accept: image/*` + a
  `9:16` body returning bytes, custom-size forwarding, unsafe-prompt refusal
  before any HTTP call, and HTTP-error → `VisualError`. Driven entirely by
  `httpx.MockTransport` (no network).
- `tests/unit/test_visual_service.py` (existing): prompt safety, 9:16 crop math
  for wide/tall sources, the article→video→AI→stock priority chain, AI-failure
  fallthrough to stock, the no-media/no-stock `VisualError`, and 30-day published
  asset cleanup.

## Test results
Quality gate run and verified at Phase 10 completion (active interpreter,
Python 3.11.0; project targets 3.12):
- Phase 10 unit tests: **20 passed, 0 failed** — `test_imagegen_provider.py` (10)
  and `test_visual_service.py` (10).
- Coverage (Phase 10 modules, scoped): **97.02%** — threshold 80%. Per module:
  `imagegen_provider` **95%**, `visual_service` **98%**.
- ruff `check` on the Phase 10 source + new test file: **0 violations** (after
  removing the two `RUF046` redundant-cast findings in `visual_service.py`).
- mypy `--strict` on the two Phase 10 source files: **0 errors in the Phase 10
  modules** (the only errors reported are the two pre-existing, out-of-scope
  `app/core/logging.py` errors — see Environment notes — pulled in transitively
  via `get_logger`).
- Toolchain: ruff 0.15.15, mypy 1.14.0, pytest 8.4.2.

## Requirements satisfied
- Req 10.1 — `VisualService.select` follows the priority pipeline (article images
  → embedded video → AI image → stock fallback).
- Req 10.2 — `PromptBuilder` builds safe prompts from title/category/keywords,
  excluding violent content and real/identifiable people; `StabilityImageProvider`
  refuses unsafe prompts before any HTTP call.
- Req 10.3 — visuals target 9:16 at 1080x1920; `compute_crop_box` centers a 9:16
  crop and the image provider requests a `9:16` aspect ratio.
- Req 10.4 — selected visuals are persisted as article assets with origin
  tracking (article/ai/stock) via the `VisualAssetStore` port.
- Req 10.5 — `cleanup_old_assets` removes assets older than 30 days whose video
  is published.
- Req 10.6 — higher-priority sources falling through to the next option is
  exercised (AI-failure → stock).
- Req 17.1–17.5 — type hints, ruff, mypy --strict (clean for the Phase 10
  modules), ≥80% coverage, docstrings; AI generation mocked via
  `httpx.MockTransport` (no live key/network, Req 17.4).

## Known limitations
- **AI image generation is the third tier, not the default.** When an article has
  its own images they are always preferred; AI generation only runs when no
  article media exists and a provider is configured.
- **Stock fallback requires at least one local background.** Property 7 guarantees
  a non-empty result only when the stock directory contains an image; with no
  media and an empty/missing stock dir, `select` raises `VisualError`.
- **AI video generation is not implemented.** The pipeline references AI video as
  a tier but Phase 10 falls through to images + stock; real AI video models are
  deferred (see Req 20.6).
- **Crop is a centered 9:16 crop.** `compute_crop_box` centers the crop; it does
  not do subject/saliency-aware cropping.

## Environment notes
- The quality gate was executed in the active interpreter, **Python 3.11.0**,
  while the project targets **3.12** (`pyproject.toml requires-python >=3.12`;
  `mypy python_version = 3.12`).
- **python-json-logger 2.0.7 is installed vs the pinned 3.2.1**, producing the
  **2 pre-existing, out-of-scope** `mypy --strict` errors in `app/core/logging.py`
  (the `pythonjsonlogger.json` import-not-found and the now-unused `type: ignore`
  on the 2.x fallback), pulled in transitively via `get_logger`. `logging.py`
  imports the formatter with a 3.x→2.x fallback at runtime, so the suite runs on
  both; the type errors are an artifact of the wrong installed version, not a
  Phase 10 change.
- Phase 10 adds **no new runtime dependency**: it reuses `httpx` (Phase 4),
  Pillow's crop math is pure-Python here, and the standard library.

## Dependencies for next phases
- Phase 11 (Video Render Engine) consumes the selected visuals (their local
  paths/URLs) as the background layers it composites with Ken Burns motion.
- Phase 19 (Content-to-Video Pipeline) drives `VisualService.select` as the
  `visuals` stage between voice generation and render.
