# Release Readiness — NewsFlow AI Desktop

This document describes how to build, verify, and distribute a release
(Requirement 16).

## Build prerequisites

- Python 3.12+
- Project dependencies installed: `pip install -e .[dev]`
- External tools on PATH for full media features: `ffmpeg`, `ffprobe`
- PyInstaller (installed with the dev extras)

## Building

The build is driven by `scripts/build.py`, which accepts `--platform`,
`--version`, and `--sign` (Requirement 16.7):

```bash
python scripts/build.py --platform windows --version 1.0.0
python scripts/build.py --platform macos   --version 1.0.0 --sign
python scripts/build.py --platform linux   --version 1.0.0
```

The script:
1. Runs the full test suite and **refuses to build** unless it passes
   (Requirement 16.2). Use `--skip-tests` only for local experimentation.
2. Invokes PyInstaller against `newsflow.spec` to produce a one-folder bundle.
3. Computes a **SHA-256 checksum** sidecar per artifact (Requirement 16.4).
4. Signs the binary when `--sign` is passed and a certificate is available
   (Requirement 16.5).

A portable ZIP is produced via `package_portable_zip` (Requirement 16.1).

## Platform packaging

| Platform | Installer format |
|----------|------------------|
| Windows  | NSIS installer + portable ZIP |
| macOS    | DMG |
| Linux    | AppImage |

## Versioning

Semantic versioning (`MAJOR.MINOR.PATCH`). Use `bump_version` in
`scripts/build.py` to compute the next version.

## Auto-update

`app/services/updater.py` checks a releases endpoint, downloads the new
artifact, verifies its SHA-256 checksum, atomically replaces the binary
(with a `.bak` backup), and restarts (Requirement 16.6).

## Verifying an artifact

```bash
# Compare the printed digest against the .sha256 sidecar
sha256sum dist/NewsFlowAI-1.0.0.zip
cat dist/NewsFlowAI-1.0.0.zip.sha256
```

## Known limitations

- Social-platform publishing requires per-platform OAuth credentials supplied at
  runtime; they are never bundled.
- Cloud TTS/AI providers require API keys; the app also supports a fully offline
  local TTS engine (NGHI-TTS / Piper) when configured.
- Code signing requires a platform certificate that is not part of this repo.
- DMG/AppImage packaging steps run on their respective host OSes.

## Quality gates (must pass before release)

- `ruff check app tests` — zero violations
- `mypy app --strict` — zero errors
- `pytest --cov=app --cov-fail-under=80` — all green, ≥80% coverage
