# Phase 12 Completed — Thumbnail Generator

**Completed:** 2026-06-01

## Summary
The thumbnail stage generates click-worthy thumbnails by compositing a video
frame with an auto-fitted headline overlay (Pillow). `ThumbnailService.generate_auto`
produces 2-3 A/B variants per video using template presets that match the four
video templates, exports each variant as PNG and JPG at 1280x720 (YouTube) and
1080x1920 (TikTok) with the headline auto-fitted to width, and persists each
thumbnail linked to its video through an injectable `ThumbnailStore` (Req 12.1,
12.2, 12.4, 12.5, 12.6). A PySide6 `QGraphicsScene` editor allows drag/resize/
recolor of text elements (Req 12.3).

## Files (full paths)

### Thumbnail service
- `app/services/thumbnail_service.py` — `ThumbnailService`, `ThumbnailResult`,
  `ThumbnailStore`, `fit_font_size`, `EXPORT_SIZES` (youtube 1280x720 / tiktok
  1080x1920), `TEMPLATE_PRESETS` (breaking/tiktok/modern/fast), `AB_VARIANTS`.

### Thumbnail editor (UI)
- `app/ui/dialogs/thumbnail_editor.py` — a `QGraphicsScene`-based editor with
  draggable/resizable/recolorable text items (Req 12.3).

### Tests
- `tests/unit/test_thumbnail_service.py` — valid image output, A/B variant count
  (clamped to 2-3), export at both resolutions and both formats (PNG/JPG),
  headline auto-fit, template presets, and DB persistence linking thumbnails to
  the video.
- `tests/unit/test_thumbnail_editor.py` — pytest-qt: adding and manipulating a
  text item (drag/resize/recolor).

## Test results
Quality gate verified at Phase 12 completion (active interpreter, Python 3.11.0;
project targets 3.12):
- Phase 12 tests: **passing** (part of the 74-test Phase 12-14 batch; the
  thumbnail-service tests run without pytest-qt, the editor test uses the `qapp`
  fixture).
- ruff clean under the **pinned** ruff 0.8.4; `mypy --strict` clean on the
  Phase 12 modules apart from the pre-existing out-of-scope `app/core/logging.py`
  errors.

## Requirements satisfied
- Req 12.1 — auto-generated thumbnail combines a video frame with a headline
  overlay and produces a valid image file.
- Req 12.2 — template presets match the four video templates.
- Req 12.3 — a `QGraphicsScene` editor allows drag/resize/recolor of text.
- Req 12.4 — 2-3 A/B variants per video.
- Req 12.5 — PNG and JPG export at 1280x720 and 1080x1920 with auto-fitted
  headline text.
- Req 12.6 — thumbnails persisted in the DB linked to their video.

## Known limitations
- **Headline fit uses Pillow's default bitmap font** unless a TrueType
  `font_path` is supplied; the auto-fit search steps font sizes to fit width.
- **A/B variation is layout-only** (banner height nudges + template colors); it
  does not vary the headline copy.

## Environment notes
- Active interpreter **Python 3.11.0** vs project target **3.12**.
- **pytest-qt is declared but not installed**; the editor test relies on the
  `qapp` fixture (see prior phases). The newer venv **ruff 0.15.15** reports
  `UP042` on the codebase-wide `(str, Enum)` convention, and
  **python-json-logger 2.0.7 vs pinned 3.2.1** yields 2 out-of-scope
  `app/core/logging.py` mypy errors — both are environment artifacts, not
  Phase 12 defects.
- Phase 12 adds **no new runtime dependency** (it uses Pillow from earlier phases
  and PySide6 for the editor).

## Dependencies for next phases
- Phase 13 (Auto Publisher) attaches the chosen thumbnail when publishing.
- Phase 11's t=2s frame grab provides the source frame for `generate_auto`.
