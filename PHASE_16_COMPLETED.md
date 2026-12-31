# Phase 16 Completed — Packaging & Release

**Completed:** 2026-06-01

## Summary
Phase 16 provides a reproducible, scriptable build and an auto-update system.
`scripts/build.py` (argparse: `--platform`, `--version`, `--sign`) bumps versions
with semantic versioning, runs the full test suite as a release gate, builds with
PyInstaller, generates a SHA-256 checksum per artifact, and packages a portable
ZIP. `AutoUpdater` checks the releases endpoint, compares versions, downloads,
verifies the checksum, replaces the binary, and restarts (Req 16.1–16.7).
`RELEASE_READY.md` documents build instructions, requirements, limitations, and
the install guide.

## Files (full paths)

### Build script
- `scripts/build.py` — `BumpLevel`, `TargetPlatform`, `Artifact`, `parse_version`,
  `bump_version`, `compute_sha256`, `write_checksum_file`, `run_tests`,
  `build_pyinstaller`, `package_portable_zip`, `collect_artifacts`,
  `build_arg_parser`, `main`.

### Auto-updater
- `app/services/updater.py` — `AutoUpdater`, `ReleaseInfo`, `parse_version`,
  `is_newer`, `sha256_file`, `UpdateError` (check → download → verify checksum →
  replace → restart).

### Release docs
- `RELEASE_READY.md` — build instructions, requirements, limitations, install
  guide.

### Tests
- `tests/unit/test_build.py` (14 tests) — version bump logic and checksum
  generation.
- `tests/unit/test_updater.py` — semantic-version comparison, checksum
  verification, and the full check→download→verify→replace→restart flow with
  mocked downloads.

## Test results
Quality gate verified at Phase 16 completion (active interpreter, Python 3.11.0;
project targets 3.12):
- `test_build.py`: **14 passed**. `test_updater.py`: passing (part of the
  Phase 16-20 batch).
- ruff clean under the **pinned** ruff 0.8.4; `mypy --strict` clean on the
  Phase 16 modules apart from the pre-existing out-of-scope `app/core/logging.py`
  errors.

## Requirements satisfied
- Req 16.1 — PyInstaller spec + portable ZIP packaging (Windows/macOS/Linux
  targets via `--platform`).
- Req 16.2 — the build runs the full test suite as a gate before producing
  artifacts.
- Req 16.3 — semantic versioning bump (`parse_version`/`bump_version`).
- Req 16.4 — SHA-256 checksum per artifact (`compute_sha256`/`write_checksum_file`).
- Req 16.5 — binary signing when a certificate is available (`--sign`).
- Req 16.6 — `AutoUpdater` downloads, verifies the checksum, replaces the binary,
  and restarts when a newer release exists.
- Req 16.7 — the build is script-driven with `--platform`, `--version`, `--sign`.

## Known limitations
- **Actual PyInstaller artifact production is environment-dependent** (needs the
  target OS toolchain and a signing certificate); the unit tests cover the
  version-bump and checksum logic with mocked builds/downloads rather than
  producing real binaries here.
- **Auto-update download is mocked in tests**; the real endpoint is configured at
  release time.

## Environment notes
- Active interpreter **Python 3.11.0** vs project target **3.12**; the venv's
  **ruff 0.15.15** `UP042` and **python-json-logger 2.0.7 vs 3.2.1** mismatch are
  pre-existing environment artifacts, not Phase 16 defects.
- Phase 16 uses PyInstaller (build-time) and the standard library (`hashlib`,
  `argparse`, `zipfile`).

## Dependencies
- Phase 16 packages everything built in Phases 1-15 (and the later content→video
  feature in Phases 17-20).
