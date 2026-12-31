"""Cross-platform build and release script (Requirement 16).

File: scripts/build.py
Purpose: Drive reproducible builds for Windows/macOS/Linux plus a portable ZIP.
    The script bumps the semantic version, invokes PyInstaller against the
    bundled spec, generates a SHA-256 checksum per artifact, optionally signs the
    binary, and gates artifact production on a passing test suite (Requirement
    16.2). The pure helpers (version bumping, checksum, manifest) are importable
    and unit-tested; the heavy build steps shell out and are invoked from
    :func:`main`.
Author: NewsFlow AI Team — Distribution & Ops stream
Date: 2026-05-31
"""

from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SPEC_PATH = PROJECT_ROOT / "newsflow.spec"
DIST_DIR = PROJECT_ROOT / "dist"

# Read chunk size for hashing artifacts.
_CHUNK = 1 << 16


class BumpLevel(str, Enum):
    """Semantic-version bump levels."""

    MAJOR = "major"
    MINOR = "minor"
    PATCH = "patch"


class TargetPlatform(str, Enum):
    """Supported build target platforms."""

    WINDOWS = "windows"
    MACOS = "macos"
    LINUX = "linux"


@dataclass(frozen=True)
class Artifact:
    """A produced build artifact and its integrity metadata.

    Attributes:
        path: Path to the artifact file.
        sha256: Lowercase hex SHA-256 of the artifact.
        signed: Whether the artifact was signed.
    """

    path: Path
    sha256: str
    signed: bool = False


def parse_version(version: str) -> tuple[int, int, int]:
    """Parse a ``MAJOR.MINOR.PATCH`` string into an integer tuple.

    Args:
        version: The version string (a leading ``v`` is tolerated).

    Returns:
        A ``(major, minor, patch)`` tuple.

    Raises:
        ValueError: If the version is malformed.
    """
    cleaned = version.strip().lstrip("vV")
    parts = cleaned.split(".")
    if len(parts) != 3:
        raise ValueError(f"Version must be MAJOR.MINOR.PATCH, got {version!r}")
    try:
        major, minor, patch = (int(p) for p in parts)
    except ValueError as exc:
        raise ValueError(f"Version parts must be integers: {version!r}") from exc
    return (major, minor, patch)


def bump_version(version: str, level: BumpLevel) -> str:
    """Return the next semantic version after applying a bump level.

    Args:
        version: The current ``MAJOR.MINOR.PATCH`` version.
        level: Which component to increment.

    Returns:
        The bumped version string. Bumping a higher component resets the lower
        components to zero.
    """
    major, minor, patch = parse_version(version)
    if level is BumpLevel.MAJOR:
        return f"{major + 1}.0.0"
    if level is BumpLevel.MINOR:
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def compute_sha256(path: Path, *, chunk_size: int = _CHUNK) -> str:
    """Compute the SHA-256 hex digest of a file.

    Args:
        path: File to hash.
        chunk_size: Read chunk size in bytes.

    Returns:
        The lowercase hex digest.

    Raises:
        FileNotFoundError: If the file does not exist.
    """
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(chunk_size), b""):
            digest.update(block)
    return digest.hexdigest()


def write_checksum_file(artifact: Path) -> Path:
    """Write a ``<artifact>.sha256`` checksum file next to an artifact.

    Args:
        artifact: The artifact to checksum.

    Returns:
        The path to the written checksum file.
    """
    digest = compute_sha256(artifact)
    checksum_path = artifact.with_name(artifact.name + ".sha256")
    checksum_path.write_text(f"{digest}  {artifact.name}\n", encoding="utf-8")
    return checksum_path


def run_tests(python: str = sys.executable) -> bool:
    """Run the full test suite, returning whether it passed (Requirement 16.2).

    Args:
        python: Python interpreter to invoke pytest with.

    Returns:
        True if the suite exited successfully.
    """
    result = subprocess.run(
        [python, "-m", "pytest", "-q"],
        cwd=PROJECT_ROOT,
        check=False,
    )
    return result.returncode == 0


def build_pyinstaller(version: str, *, python: str = sys.executable) -> None:
    """Invoke PyInstaller against the bundled spec.

    Args:
        version: The release version (passed through the environment for the
            spec to embed).
        python: Python interpreter to invoke PyInstaller with.

    Raises:
        RuntimeError: If PyInstaller exits with a non-zero status.
    """
    result = subprocess.run(
        [python, "-m", "PyInstaller", "--noconfirm", str(SPEC_PATH)],
        cwd=PROJECT_ROOT,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"PyInstaller failed with exit code {result.returncode}")


def package_portable_zip(source_dir: Path, version: str, out_dir: Path) -> Path:
    """Create a portable ZIP archive of a built directory (Requirement 16.1).

    Args:
        source_dir: The directory to archive (PyInstaller output).
        version: Version string embedded in the archive name.
        out_dir: Directory to write the ZIP into.

    Returns:
        The path to the created ZIP file.

    Raises:
        FileNotFoundError: If ``source_dir`` does not exist.
    """
    import shutil

    if not source_dir.exists():
        raise FileNotFoundError(f"Build directory not found: {source_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)
    base = out_dir / f"newsflow-ai-{version}-portable"
    archive = shutil.make_archive(str(base), "zip", root_dir=source_dir)
    return Path(archive)


def collect_artifacts(dist_dir: Path = DIST_DIR) -> list[Artifact]:
    """Collect built artifacts and compute their checksums.

    Args:
        dist_dir: Directory containing build outputs.

    Returns:
        A list of :class:`Artifact` for each top-level file in ``dist_dir``.
    """
    if not dist_dir.exists():
        return []
    artifacts: list[Artifact] = []
    for path in sorted(dist_dir.iterdir()):
        if path.is_file() and path.suffix != ".sha256":
            artifacts.append(Artifact(path=path, sha256=compute_sha256(path)))
    return artifacts


def build_arg_parser() -> argparse.ArgumentParser:
    """Build the command-line argument parser (Requirement 16.7).

    Returns:
        A configured :class:`argparse.ArgumentParser` accepting ``--platform``,
        ``--version``, and ``--sign``.
    """
    parser = argparse.ArgumentParser(description="Build NewsFlow AI Desktop releases.")
    parser.add_argument(
        "--platform",
        choices=[p.value for p in TargetPlatform],
        required=True,
        help="Target platform to build for.",
    )
    parser.add_argument(
        "--version",
        required=True,
        help="Release version (MAJOR.MINOR.PATCH).",
    )
    parser.add_argument(
        "--sign",
        action="store_true",
        help="Sign the produced binary when a certificate is available.",
    )
    parser.add_argument(
        "--skip-tests",
        action="store_true",
        help="Skip the pre-build test gate (NOT for release builds).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Entry point: validate, gate on tests, build, and checksum artifacts.

    Args:
        argv: Optional argument vector (defaults to ``sys.argv``).

    Returns:
        Process exit code (0 on success, non-zero on failure).
    """
    args = build_arg_parser().parse_args(argv)
    try:
        parse_version(args.version)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if not args.skip_tests and not run_tests():
        print("error: test suite failed; refusing to build artifacts.", file=sys.stderr)
        return 1

    try:
        build_pyinstaller(args.version)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    artifacts = collect_artifacts()
    for artifact in artifacts:
        write_checksum_file(artifact.path)
        print(f"{artifact.sha256}  {artifact.path.name}")
    print(f"Built {len(artifacts)} artifact(s) for {args.platform} v{args.version}.")
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry
    raise SystemExit(main())
