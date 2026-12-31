# Phase 18 Completed — Real Render Backend (MoviePy/FFmpeg)

**Completed:** 2026-06-01

## Summary
`RenderService` now has a concrete backend. `MoviePyRenderBackend` implements the
`RenderBackend` protocol (`encode` / `grab_frame` / `probe_valid`) and turns a
backend-agnostic `CompositionPlan` into a 9:16 H.264/AAC MP4 using MoviePy +
FFmpeg: a background visual scaled to fill the vertical frame, Ken Burns motion
on still images, subtitle `TextClip`s timed from the plan's cues, an optional
watermark, a lower-third (source + datetime), and an audio mix of the voice track
(plus optional background music). It grabs a thumbnail at t=2s and validates the
output with `ffprobe` (a real video stream must be present).

The compositing decisions live in a pure, testable helper —
`describe_clip_build(plan, *, background, watermark_path, fps) -> ClipBuildSpec` —
which resolves output dimensions, total duration (the end of the last subtitle
cue, with a 1.0s floor when there are none), and which layers are present, all
without invoking MoviePy. This keeps the unit suite encoding-free while a gated
integration test renders one real short clip when FFmpeg is available.

## Files created / changed (full paths)

### Render backend
- `app/services/render_backend.py` — `MoviePyRenderBackend`, `ClipBuildSpec`,
  `describe_clip_build`, `parse_resolution`, and the `BackgroundProvider` alias.

### Tests
- `tests/unit/test_render_backend.py` (10 tests, 1 gated integration test).

## Test results
- Render backend tests: **9 passed, 1 skipped** (the skip is the gated real-render
  integration test — runs only with MoviePy + FFmpeg installed).
- ruff: clean on `app/services/render_backend.py` and its test.
- mypy `--strict`: clean on `app/services/render_backend.py` (residual errors are
  the pre-existing `app/core/logging.py` environment stub issues, out of scope).

## Requirements satisfied
- Req 20.2 — a concrete `RenderBackend` (MoviePy/FFmpeg) composing background +
  Ken Burns + voice + timed subtitles + watermark + lower-third into 9:16.
- Req 20.3 — H.264/AAC output validated by `ffprobe`; a thumbnail frame is grabbed
  at the 2-second mark.
- Req 11.x reuse — slots into the existing `RenderService` + `RenderWorker`
  (process-pool) seam, so the heavy encode stays isolated (Req 11.8).
- Req 17.1–17.5 — type hints, ruff, mypy --strict (on the module), docstrings, and
  encoding-free unit tests via the pure `describe_clip_build` helper.
- Req 17.6 — a gated integration test renders one real clip when FFmpeg is present.

## Known limitations
- **Heavy MoviePy/FFmpeg work runs only when the libraries are installed.** Unit
  tests never encode; the gated integration test skips without MoviePy + FFmpeg.
- **MoviePy 1.x API (`moviepy.editor`).** The backend imports from
  `moviepy.editor`, matching the pinned `moviepy==1.0.3`. Under MoviePy 2.x (where
  `moviepy.editor` is removed) the gated integration test skips; the pinned
  version is the supported target.
- **Background selection is provider-driven.** The backend uses an injected
  `BackgroundProvider` (defaulting to a solid color when none is supplied); the
  pipeline (Phase 19) supplies the first selected visual.

## Environment notes
- Pinned toolchain is ruff 0.8.4 / mypy 1.14.0. The verification environment here
  carries a newer ruff; the only note it raises is the pre-existing Phase-6
  `UP047`, out of scope for this phase.
- No git repository is initialized in the workspace, so the commit doc records the
  intended commit rather than a created one.

## Dependencies for next phases
- Phase 19's `VideoPipelineService` builds a `RenderSpec` and calls
  `RenderService.render`, which now drives this real backend.
