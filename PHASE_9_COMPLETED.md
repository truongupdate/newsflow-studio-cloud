# Phase 9 Completed — Voice Generator

**Completed:** 2026-06-01

## Summary

The voice generation stage is complete end-to-end. `VoiceService.generate` converts
a script's narration text into a normalized MP3 audio track via a priority-ordered
TTS provider registry (Requirement 9.1), with hash-based caching so identical
`(text, voice_id)` requests never re-synthesize (Property 6, Req 9.3). Audio is
normalized to ~-14 LUFS / 128 kbps / 44.1 kHz via FFmpeg loudnorm filter, probed
for duration with ffprobe, and recorded in the `voices` table per article
(Req 9.2, 9.6). A preview path produces temporary MP3s for inline playback without
persisting to history (Req 9.4). Batch generation runs on a background worker with
per-item progress callbacks (Req 9.5).

The service depends on injectable ports (`TTSRegistry`, `AudioNormalizer`,
`VoiceStore`) so the full unit suite runs with fakes and no network access
(Req 17.4). The `TTSRegistry` implements priority-ordered fallthrough: when the
primary provider fails with `TTSProviderError`, the next configured provider is
tried automatically (Property 7). An empty registry surfaces a clear error rather
than crashing (Req 9.1).

## Files created / changed

### Voice generation service & cache
- `app/services/voice_service.py` (313 lines)
- `app/services/audio_cache.py` (hash-based filesystem cache)
- `app/services/providers/tts_provider.py` (TTSProvider protocol, TTSRegistry)
- `app/services/providers/nghitts_provider.py` (local Piper/ONNX TTS)

### Workers
- `app/workers/voice_worker.py` (batch voice generation worker)

### Tests
- `tests/unit/test_voice_service.py` (9 tests: registry priority/fallthrough,
  hash stability, generate/cache/preview, batch progress)
- `tests/unit/test_audio_cache.py` (cache hit/miss, key collision prevention)
- `tests/unit/test_tts_provider.py` (provider protocol conformance)
- `tests/unit/test_nghitts_provider.py` (local TTS provider)

### Docs
- `docs/commits/PHASE_9_COMMIT.md`
- `CHANGELOG.md` (Phase 9 entry)

## Test results

Quality gate verified at Phase 9 completion (`.venv`, Python 3.12.10):
- Phase 9 unit tests: **9 passed, 0 failed** (`test_voice_service.py`)
- Full unit suite: **985 passed, 0 failed** (excluding gated integration tests)
- Coverage (project-wide `app`): **85%** — threshold 80%. Phase 9 modules:
  `voice_service` 94%, `audio_cache` 100%, `tts_provider` 92%
- ruff `check app tests`: **0 violations**
- mypy `app --strict`: **0 errors across 145 source files**

## Requirements satisfied

- Req 9.1 — multiple TTS providers in configurable priority order (ElevenLabs,
  Vbee, FPT, local NGHI-TTS/Piper), with API keys stored in Settings
- Req 9.2 — MP3 output at ≥128 kbps, 44100 Hz, normalized to ~-14 LUFS via FFmpeg
  loudnorm filter, with duration detected via ffprobe
- Req 9.3 — hash-based caching: identical `(text, voice_id)` served from cache
  without re-synthesizing (Property 6)
- Req 9.4 — preview generates temporary MP3 for inline playback without recording
  to history
- Req 9.5 — batch generation runs on background worker with progress callbacks
- Req 9.6 — generated voices recorded in history per article
- Req 17.1–17.5 — type hints, ruff, mypy --strict, ≥80% coverage, docstrings
- Req 17.4 — TTS provider and store mocked in unit tests; no live API key required

## Known limitations

- **FFmpeg/ffprobe required for normalization and duration detection.** The service
  raises `TTSProviderError` when these binaries are unavailable. Unit tests mock
  the normalizer; production requires FFmpeg on PATH.
- **Provider quality varies.** The service guarantees valid MP3 output and correct
  duration, but voice naturalness depends on the configured TTS model.
- **No voice cloning or fine-tuning.** The service uses provider-supplied voices
  as-is; custom voice training is out of scope.
- **Cache is filesystem-only.** No distributed cache or CDN integration; each
  machine maintains its own cache directory.

## Dependencies for next phases

- Phase 10 (Visual Generator) is independent
- Phase 11 (Video Render Engine) consumes `VoiceResult.audio_path` and
  `duration_sec` for audio track composition and subtitle timing
- Phase 19 (Content-to-Video Pipeline) orchestrates voice → visuals → render

## Environment notes

- Quality gate executed in `.venv` (Python 3.12.10) with pinned toolchain:
  ruff 0.8.4, mypy 1.14.0, pytest 8.3.4
- Phase 9 adds no new runtime dependency beyond FFmpeg (external binary)
- No git repository initialized; commit doc records intended commit

