"""Auto-update service.

File: app/services/updater.py
Purpose: Check a releases endpoint for a newer version, download the artifact,
    verify its SHA-256 checksum, atomically replace the running binary, and
    restart the application (Requirement 16.6). All network and filesystem
    access is injectable so the flow is fully mockable in tests.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from app_newsflow_legacy.core.exceptions import NewsFlowError
from app_newsflow_legacy.core.logging import get_logger

logger = get_logger(__name__)

# Chunk size for streamed downloads.
_DOWNLOAD_CHUNK = 1 << 16


class UpdateError(NewsFlowError):
    """Raised when any step of the auto-update flow fails."""


@dataclass(frozen=True)
class ReleaseInfo:
    """Metadata describing an available release.

    Attributes:
        version: Semantic version string (``MAJOR.MINOR.PATCH``).
        url: Download URL for the artifact.
        sha256: Expected lowercase hex SHA-256 of the artifact.
        notes: Optional human-readable release notes.
    """

    version: str
    url: str
    sha256: str
    notes: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ReleaseInfo:
        """Build a :class:`ReleaseInfo` from a parsed JSON object.

        Args:
            data: Mapping with ``version``, ``url``, and ``sha256`` keys.

        Returns:
            A populated :class:`ReleaseInfo`.

        Raises:
            UpdateError: If a required field is missing.
        """
        try:
            return cls(
                version=str(data["version"]),
                url=str(data["url"]),
                sha256=str(data["sha256"]).lower(),
                notes=str(data.get("notes", "")),
            )
        except KeyError as exc:
            raise UpdateError(f"Release metadata missing field: {exc}") from exc


def parse_version(version: str) -> tuple[int, int, int]:
    """Parse a semantic version string into a comparable tuple.

    Leading ``v`` and pre-release/build suffixes (after ``-`` or ``+``) are
    ignored for comparison purposes.

    Args:
        version: A version string such as ``"1.2.3"`` or ``"v1.2.3-rc1"``.

    Returns:
        A ``(major, minor, patch)`` integer tuple.

    Raises:
        UpdateError: If the core version cannot be parsed.
    """
    cleaned = version.strip().lstrip("vV")
    for sep in ("-", "+"):
        if sep in cleaned:
            cleaned = cleaned.split(sep, 1)[0]
    parts = cleaned.split(".")
    try:
        major = int(parts[0])
        minor = int(parts[1]) if len(parts) > 1 else 0
        patch = int(parts[2]) if len(parts) > 2 else 0
    except (ValueError, IndexError) as exc:
        raise UpdateError(f"Invalid version string: {version!r}") from exc
    return (major, minor, patch)


def is_newer(candidate: str, current: str) -> bool:
    """Return whether ``candidate`` is a strictly newer version than ``current``.

    Args:
        candidate: The version offered by the releases endpoint.
        current: The currently installed version.

    Returns:
        True if ``candidate`` > ``current`` by semantic-version ordering.
    """
    return parse_version(candidate) > parse_version(current)


def sha256_file(path: Path, *, chunk_size: int = _DOWNLOAD_CHUNK) -> str:
    """Compute the SHA-256 of a file.

    Args:
        path: File to hash.
        chunk_size: Read chunk size in bytes.

    Returns:
        The lowercase hex digest.
    """
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(chunk_size), b""):
            digest.update(block)
    return digest.hexdigest()


class AutoUpdater:
    """Coordinates the check → download → verify → replace → restart flow.

    Network access uses an injected ``httpx.Client`` and process restart uses an
    injected ``restart`` callable, both of which default to real implementations
    but are overridden in tests.
    """

    def __init__(
        self,
        *,
        endpoint: str,
        current_version: str,
        client: httpx.Client | None = None,
        restart: Any = None,
        target_path: Path | None = None,
    ) -> None:
        """Initialize the updater.

        Args:
            endpoint: URL returning JSON release metadata.
            current_version: The running application version.
            client: Optional shared ``httpx.Client``.
            restart: Optional restart callable; defaults to :meth:`_default_restart`.
            target_path: Path of the binary to replace; defaults to ``sys.executable``.
        """
        self._endpoint = endpoint
        self._current_version = current_version
        self._client = client or httpx.Client(timeout=30.0)
        self._restart = restart or self._default_restart
        self._target_path = target_path or Path(sys.executable)

    def check(self) -> ReleaseInfo | None:
        """Query the releases endpoint for an available newer version.

        Returns:
            A :class:`ReleaseInfo` if a strictly newer version is available,
            otherwise None.

        Raises:
            UpdateError: If the request fails or returns invalid metadata.
        """
        try:
            response = self._client.get(self._endpoint)
            response.raise_for_status()
            payload = response.json()
        except httpx.HTTPError as exc:
            raise UpdateError(f"Update check failed: {exc}") from exc
        except ValueError as exc:
            raise UpdateError("Update endpoint returned invalid JSON.") from exc

        release = ReleaseInfo.from_dict(payload)
        if is_newer(release.version, self._current_version):
            logger.info(
                "Update available: %s -> %s", self._current_version, release.version
            )
            return release
        return None

    def download(self, release: ReleaseInfo, dest_dir: Path) -> Path:
        """Download a release artifact to a destination directory.

        Args:
            release: The release to download.
            dest_dir: Directory to write the artifact into (created if absent).

        Returns:
            Path to the downloaded artifact.

        Raises:
            UpdateError: If the download fails.
        """
        dest_dir.mkdir(parents=True, exist_ok=True)
        filename = release.url.rsplit("/", 1)[-1] or f"newsflow-{release.version}"
        dest = dest_dir / filename
        try:
            with self._client.stream("GET", release.url) as response:
                response.raise_for_status()
                with dest.open("wb") as handle:
                    for chunk in response.iter_bytes(_DOWNLOAD_CHUNK):
                        handle.write(chunk)
        except httpx.HTTPError as exc:
            raise UpdateError(f"Download failed: {exc}") from exc
        logger.info("Downloaded update artifact to %s", dest)
        return dest

    def verify(self, artifact: Path, release: ReleaseInfo) -> None:
        """Verify a downloaded artifact's checksum against the release metadata.

        Args:
            artifact: Path to the downloaded file.
            release: The release whose ``sha256`` is the expected digest.

        Raises:
            UpdateError: If the file is missing or the checksum does not match.
        """
        if not artifact.exists():
            raise UpdateError(f"Artifact not found: {artifact}")
        actual = sha256_file(artifact)
        if actual.lower() != release.sha256.lower():
            raise UpdateError(
                f"Checksum mismatch: expected {release.sha256}, got {actual}"
            )
        logger.info("Checksum verified for %s", artifact)

    def replace_binary(self, artifact: Path) -> Path:
        """Atomically replace the target binary with the new artifact.

        The current binary is backed up to ``<target>.bak`` before replacement so
        a failed swap can be recovered.

        Args:
            artifact: The verified replacement artifact.

        Returns:
            The path to the replaced target binary.

        Raises:
            UpdateError: If the replacement fails.
        """
        target = self._target_path
        backup = target.with_suffix(target.suffix + ".bak")
        try:
            if target.exists():
                shutil.copy2(target, backup)
            # os.replace is atomic on the same filesystem.
            os.replace(artifact, target)
        except OSError as exc:
            raise UpdateError(f"Failed to replace binary: {exc}") from exc
        logger.info("Replaced binary at %s (backup at %s)", target, backup)
        return target

    def _default_restart(self) -> None:  # pragma: no cover - process-level effect
        """Restart the current process by re-executing the target binary."""
        os.execv(str(self._target_path), [str(self._target_path), *sys.argv[1:]])

    def apply_update(self, release: ReleaseInfo, work_dir: Path) -> None:
        """Run the full download → verify → replace → restart sequence.

        Args:
            release: The release to apply.
            work_dir: Scratch directory for the downloaded artifact.

        Raises:
            UpdateError: If any step fails (restart is invoked only on success).
        """
        artifact = self.download(release, work_dir)
        self.verify(artifact, release)
        self.replace_binary(artifact)
        logger.info("Update applied; restarting into %s", release.version)
        self._restart()

    def update_if_available(self, work_dir: Path) -> bool:
        """Check for and apply an update if one is available.

        Args:
            work_dir: Scratch directory for the downloaded artifact.

        Returns:
            True if an update was applied (process restart initiated), False if
            already up to date.
        """
        release = self.check()
        if release is None:
            return False
        self.apply_update(release, work_dir)
        return True

    def close(self) -> None:
        """Close the underlying HTTP client."""
        self._client.close()
