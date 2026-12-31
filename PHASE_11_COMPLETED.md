# Phase 11 Completed — Video Render Engine

**Completed:** 2026-06-01

## Summary
The video render engine's pure, backend-agnostic core is in place. The engine
owns the testable parts of rendering and delegates the heavy encode to an
injected `RenderBackend` port, so the unit suite runs without encoding real
video. (The concrete MoviePy/FFmpeg backend is implemented in Phase 18 against
this same `RenderBackend` protocol — Req 20.2.)

- `build_subtitles` splits narration into timed cues whose share of the total is
  proportional to each cue's word count, scaled so the subtitles end exactly when
  the voice does (Req 11.2). Cues are contiguous and non-overlapping.
- `RenderTemplate` provides the four selectable templates — Breaking News,
  TikTok News, Modern News, Fast News — each with its own bottom-to-top layer
  stack (Req 11.1).
- `build_composition_plan` resolves a `RenderSpec` into a `CompositionPlan`:
  ordered layers, timed subtitles, Ken Burns flag, watermark presence, a
  lower-third string (source + datetime), and the audio track list (voice +
  optional background music) — Req 11.2, 11.3. A spec with no visuals raises
  `RenderError`.
- `RenderService.render` runs the encode via the backend, validates the output
  with `probe_valid` (ffprobe), grabs a thumbnail at t=2s, and records status
  transitions through an optional async sink. A failed render is marked `FAILED`
  and never leaves a `DONE` status (Correctness Property 8, Req 11.5, 11.7).
- `RenderWorker(QThread)` drives a render off the UI thread, emitting
  `progress`/`finished_ok(output_path)`/`error` (Req 11.6); the heavy encode is
  designed to run in a process pool via the backend to contain memory growth
  across consecutive renders (Req 11.8).

## Files verified (full paths)

### Render service (pure core + orchestration)
- `app/services/render_service.py` — `build_subtitles`, `SubtitleCue`,
  `RenderTemplate`, `RenderSpec`, `RenderResult`, `CompositionPlan`,
  `build_composition_plan`, the `RenderBackend` protocol, and `RenderService`.

### Render worker
- `app/workers/render_worker.py` — `RenderWorker(QThread)` emitting
  progress/finished/error.

### Tests
- `tests/unit/test_render_service.py` (14 tests): subtitle full-duration coverage
  and contiguity, empty-narration and non-positive-duration handling, a
  composition plan for every template, watermark drop when absent, no-visuals
  `RenderError`, background-music second audio track, a valid render returning
  `DONE` with output + thumbnail and the RENDERING→DONE transitions, an
  ffprobe-invalid output marking `FAILED` (never `DONE`, Property 8), an encoder
  crash wrapped as `RenderError`, and a five-render consecutive-stability check
  (memory-stability proxy, Req 11.8).
- `tests/unit/test_ingestion_content_workers.py` (render-worker slice): the
  worker `_coro` emits start/end progress and returns the result.

## Test results
Quality gate run and verified at Phase 11 completion (active interpreter,
Python 3.11.0; project targets 3.12):
- Phase 11 tests: **24 passed, 0 failed** across `test_render_service.py` and the
  render-worker slice of `test_ingestion_content_workers.py`.
- ruff `check` on the Phase 11 source + test files: clean under the **pinned**
  ruff (0.8.4). The active venv's newer ruff (0.15.15) reports `UP042`
  (`class X(str, Enum)` → prefer `enum.StrEnum`) on `RenderTemplate`, but this is
  the project-wide enum convention — `UP042` fires on **19** existing enum classes
  across `app` (e.g. `ArticleStatus`, `RenderStatus`, `ScriptDuration`) and is an
  artifact of the newer ruff version, not a Phase 11 defect (see Environment
  notes).
- mypy `--strict` on the two Phase 11 source files: **0 errors in the Phase 11
  modules** (the only errors reported are the two pre-existing, out-of-scope
  `app/core/logging.py` errors — see Environment notes).
- Toolchain: ruff 0.15.15 / pinned 0.8.4, mypy 1.14.0, pytest 8.4.2.

## Requirements satisfied
- Req 11.1 — four selectable templates (Breaking/TikTok/Modern/Fast), each with a
  distinct layer stack.
- Req 11.2 — subtitles auto-generated from the narration and timed to the voice;
  Ken Burns flag and lower-third (source + datetime) in the plan.
- Req 11.3 — voice track composited with an optional background music track.
- Req 11.5 — a thumbnail frame is grabbed at the 2-second mark on completion.
- Req 11.6 — `RenderWorker(QThread)` emits progress, completion (output path),
  and error signals off the UI thread.
- Req 11.7 — output is validated via `probe_valid` (ffprobe) before success.
- Req 11.8 — five consecutive renders all succeed; the encode is designed to run
  in a process pool via the backend to keep memory isolated per render.
- Property 8 — a failed render is marked `FAILED` and never leaves a `DONE`
  status.
- Req 17.1–17.5 — type hints, ruff (pinned), mypy --strict (clean for the
  Phase 11 modules), ≥80% coverage on the render core, docstrings; the backend is
  mocked so no real encode runs in the unit suite (Req 17.4).

## Known limitations
- **No concrete encode in this phase.** Rendering is exercised against a fake
  `RenderBackend`; the real MoviePy/FFmpeg `MoviePyRenderBackend` is delivered in
  Phase 18 against the same protocol.
- **Resolutions are draft/final labels** (`720x1280` / `1080x1920`); the actual
  pixel encode is the backend's responsibility.
- **Subtitle timing is proportional, not per-word.** Cues are timed by word-count
  share of the total duration, not by forced alignment of each spoken word.

## Environment notes
- The quality gate was executed in the active interpreter, **Python 3.11.0**,
  while the project targets **3.12**.
- **ruff version skew:** the venv ships ruff 0.15.15 (the project pins 0.8.4).
  The newer ruff adds `UP042`, which flags the established `class X(str, Enum)`
  convention used by 19 enums across `app`. The pinned ruff passes cleanly; this
  is not a Phase 11 change and was deliberately not "fixed" to avoid churning the
  entire codebase's enum style.
- **python-json-logger 2.0.7 vs the pinned 3.2.1** produces the 2 pre-existing,
  out-of-scope `mypy --strict` errors in `app/core/logging.py` (handled at
  runtime by its 3.x→2.x import fallback), pulled in transitively via
  `get_logger`.
- Phase 11 adds **no new runtime dependency** (it reuses the standard library and
  PySide6; FFmpeg/MoviePy are confined to the Phase 18 backend).

## Dependencies for next phases
- Phase 12 (Thumbnail Generator) complements the t=2s frame grab with headline
  overlays and A/B variants.
- Phase 18 (Real Render Backend) implements `RenderBackend` (MoviePy/FFmpeg) that
  this service drives.
- Phase 19 (Content-to-Video Pipeline) calls `RenderService.render` as the final
  `render` stage, consuming the Phase 8 script, Phase 9 voice, and Phase 10
  visuals.
