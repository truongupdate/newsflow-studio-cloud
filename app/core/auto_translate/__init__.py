"""Auto translate/dub/subtitle pipeline.

This package splits the former monolithic ``auto_translate_video`` module into
single-responsibility units:

- :mod:`app.core.auto_translate.text_utils` - pure, side-effect-free helpers
  (JSON/SRT validation, OCR/transcript heuristics, geometry, language
  detection). Independently testable without any pipeline state.
- :mod:`app.core.auto_translate.models` - shared dataclasses and the
  translator adapter.
- :mod:`app.core.auto_translate.context` - the per-run/per-round context object
  passed to every stage.
- :mod:`app.core.auto_translate.artifacts` - typed outputs of each pipeline
  stage (probe -> asr -> translate -> tts -> render).
- :mod:`app.core.auto_translate.stages` - the independent pipeline stages.
- :mod:`app.core.auto_translate.evaluation` - the per-round quality gate.
- :mod:`app.core.auto_translate.orchestrator` - the round loop that wires the
  stages together.

The legacy module :mod:`app.core.auto_translate_video` re-exports the public
names so existing imports keep working.
"""
