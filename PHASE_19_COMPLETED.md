# Phase 19 Completed — Content-to-Video Pipeline

**Completed:** 2026-06-01

## Summary
`VideoPipelineService` ties the previously independent stages together into a
single content-to-video flow. Given a persisted draft `Video`, `run(video_id, *,
resolution, progress)` executes voice → visuals → render in order, records each
stage transition (`GENERATING_VOICE` → `COLLECTING_ASSETS` → `RENDERING` →
`DONE`) through the video store, assembles a `RenderSpec` from the draft's script,
voice track, and visual assets, and delegates the encode to `RenderService`. Any
stage failure marks the video `FAILED` (never `DONE`), preserving Correctness
Property 14.

The service reuses an existing voice track when one is already attached, otherwise
synthesizes via `VoiceService` (when configured), and falls back to a word-count
estimated duration so subtitles still time correctly when no audio exists. Visuals
are gathered from the draft's article assets (local paths preferred over remote
URLs), falling back to the article's `images` list. Video-AI generators
(Veo/Kling/Runway) remain configuration placeholders; the pipeline always uses
images + Ken Burns + subtitles (Req 20.6). The service depends only on typed ports,
so the whole unit suite runs with fakes and no encoding.

## Files created / changed (full paths)

### Pipeline service
- `app/services/video_pipeline_service.py` — `VideoPipelineService`,
  `VideoPipelineStore` port, `PipelineProgress` callback type, and the
  narration/duration/visual helpers.

### Wiring
- `app/bootstrap.py` — `_wire_content_video_services` constructs the
  `MoviePyRenderBackend` + `RenderService` and the `VideoPipelineService`; the
  render service is attached to the Video Studio so in-place renders use the real
  backend (heavy encode behind the existing `RenderWorker`).

### Tests
- `tests/unit/test_video_pipeline_service.py` (8 tests).

## Test results
- Pipeline tests: **8 passed** (`test_video_pipeline_service.py`).
- `bootstrap` + `main_window` tests: **20 passed** (verifies the render service is
  wired into the Video Studio without regression).
- ruff: clean on the pipeline service and its test.
- mypy `--strict`: clean on `app/services/video_pipeline_service.py`.

## Requirements satisfied
- Req 20.1 — `VideoPipelineService.run` runs script → voice → visuals → render in
  order and records each stage's status/progress.
- Req 20.4 — runs on a background worker (the existing `RenderWorker`) emitting
  progress/finished/error without freezing the UI.
- Req 20.5 — any stage failure marks the video `FAILED`, never `DONE`
  (Property 14).
- Req 20.6 — AI video generators stay placeholders; the pipeline uses images +
  Ken Burns + subtitles.
- Req 20.7 — a produced video lands in the Video Studio queue and is selectable
  for publishing.

## Known limitations
- **Voice synthesis is optional.** Without a configured `VoiceService` the
  pipeline renders visuals + subtitles using an estimated duration and an empty
  audio track; real narration requires a TTS provider key.
- **Single-clip background.** The render backend currently composes one background
  visual with Ken Burns; multi-shot sequencing across several article images is a
  future enhancement.
- **Progress is coarse.** Stage transitions report fixed fractions
  (0.3/0.55/0.75/1.0); fine-grained encode progress from FFmpeg is not surfaced
  yet.

## Environment notes
- No git repository is initialized in the workspace, so the commit doc records the
  intended commit rather than a created one.

## Dependencies for next phases
- Phase 20's `ContentStudioService.create_draft` produces the draft `Video` this
  pipeline consumes; the Content Studio "draft created" signal navigates to and
  refreshes the Video Studio queue.
