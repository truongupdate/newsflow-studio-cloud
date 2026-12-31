"""Platform-name and privacy normalisation for Reup uploads.

Extracted from ``reup_tab.py``. These map the UI's internal platform key and
privacy strings onto the values the upload-queue / uploaders expect. Pure
functions, no widget state.
"""

from __future__ import annotations

# UI uses "facebook-reels"; the upload layer expects plain "facebook".
_UPLOAD_PLATFORM_ALIASES = {"facebook-reels": "facebook"}

_CANONICAL_PRIVACY = {"public", "private", "unlisted"}

# Platform-specific privacy labels collapsed to the canonical set.
_PRIVACY_ALIASES = {
    "publish": "public",
    "public_to_everyone": "public",
    "self_only": "private",
    "mutual_follow_friends": "private",
    "follower_of_creator": "private",
}


def upload_platform(platform: str) -> str:
    """Return the platform key expected by the upload queue/uploaders."""
    return _UPLOAD_PLATFORM_ALIASES.get(platform, platform)


def upload_privacy(value: str) -> str:
    """Normalise a privacy string to one of ``public``/``private``/``unlisted``.

    Unknown values fall back to the safest option, ``private``.
    """
    normalized = str(value or "private").strip().lower()
    if normalized in _CANONICAL_PRIVACY:
        return normalized
    return _PRIVACY_ALIASES.get(normalized, "private")
