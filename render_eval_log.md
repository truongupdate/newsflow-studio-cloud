# Render Eval Log

## Iteration v6

- Focus: tighten old-subtitle lane selection, keep new subtitles anchored to the old lane, and reduce false blur on document text / watermarks.
- Code changes:
  - `app/core/target_subtitle_generator.py`
  - `app/core/subtitle_overlay.py`
  - `app/core/video_text_processing_pipeline.py`
  - `app/core/auto_translate/stages/render.py`
  - related regression tests
- Behavior changes:
  - Preserve `text`, `confidence`, and `frame_count` from timeline JSON.
  - Prefer stable subtitle lanes for `same_as_original`.
  - Reject single-frame empty visual boxes unless they belong to a stable lane.
  - Do not blur title/top/side overlay unless `remove_watermarks=True`.
  - Keep `watermark_center/right` only when they stay inside the stable subtitle lane.

## Verification

- Unit tests: `117 passed`
- Real video probe: 9/9 clips under `C:\Users\truon\Downloads\videotesst`
- Probe summary: `.tmp/videotesst_subtitle_detect_v6/summary.json`
- Contact sheets: `.tmp/videotesst_subtitle_detect_v6/contact_sheets/`

## Notable Probe Results

- `TikVideo.App_7648570146021476200-hd.mp4`: `det=114`, `timeline=35`, `filtered=3`, `target_bbox=3/3`
- `downloadvideoVN_-_has Logo.mp4`: `det=144`, `timeline=60`, `filtered=16`, `target_bbox=13/16`

## Notes

- The pipeline is now much more conservative about non-subtitle text.
- Dense clips with multiple on-screen captions may still need another tuning pass if the goal is to preserve every possible subtitle-like region.
