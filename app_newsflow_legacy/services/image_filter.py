"""Article image filtering (shared, dependency-free).

File: app/services/image_filter.py
Purpose: Decide whether an image URL is a genuine article photo rather than site
    chrome (logos, social/share icons, avatars, badges, tracking pixels, vector
    or animation assets). Kept in its own tiny, dependency-free module so both
    the heavy extraction engine and the lightweight read/projection layer can
    apply the *same* rule without the read layer importing trafilatura/newspaper.
Author: NewsFlow AI Team — Ingestion stream
Date: 2026-06-01
"""

from __future__ import annotations

import re

__all__ = [
    "JUNK_IMAGE_TOKENS",
    "NON_PHOTO_EXTENSIONS",
    "is_content_image",
    "is_editorial_gif",
]

# Substrings flagging non-content site chrome (social/share icons, logos,
# badges, avatars, tracking pixels) that must not be treated as article images.
# Matched case-insensitively against the image URL path. VN outlets serve these
# as small ``.svg``/``.png`` assets under ``/image/`` or ``*-static.*`` hosts.
JUNK_IMAGE_TOKENS: tuple[str, ...] = (
    "icon",
    "logo",
    "/image/",
    "sprite",
    "placeholder",
    "loading",
    "pixel",
    "tracking",
    "1x1",
    "blank",
    "spacer",
    "share",
    "facebook",
    "twitter",
    "tiktok",
    "youtube",
    "zalo",
    "instagram",
    "handle_cert",
    "/banner",
    "watermark",
    "graphics/",
    "menu-",
)

# Image extensions that are never article photos (vector icons / animations).
NON_PHOTO_EXTENSIONS: frozenset[str] = frozenset({"svg", "gif"})

# Distinguish genuine user/profile avatars (site chrome) from real article
# photos. Vietnamese VCCorp outlets (Kenh14, Soha, CafeF, GenK) name the main
# article/representative image ``avatar<timestamp>...`` or ``ava-<timestamp>...``
# on their CDN, so a blanket ``avatar``/``ava`` substring match wrongly drops the
# lead image. An ``ava``/``avatar`` token immediately followed by digits (with an
# optional separating dash) is therefore treated as a real photo; otherwise it is
# treated as site chrome (``/avatar/``, ``user-avatar.png``, ``avatars/``, ``ava.png``).
_AVATAR_PHOTO_RE = re.compile(r"(?:^|[/_-])ava(?:tar)?-?\d")
_AVATAR_CHROME_RE = re.compile(r"(?:^|[/_-])ava(?:tar)?s?(?:[/._-]|$)")

# VCCorp/Dan Tri CDNs serve author-byline avatars and inline icons as a tiny
# square ``/zoom/<w>_<h>/`` (or ``/zoom/<w>x<h>/``) variant, e.g. ``zoom/36_36``
# or ``zoom/48_48``. Real article photos are resized far larger (``thumb_w/640``,
# ``zoom/200_355``), so a small square ``zoom`` thumbnail is site chrome, not an
# article image. The threshold (<= 120px on both sides) keeps genuine photos.
_SMALL_ZOOM_THUMB_RE = re.compile(r"/zoom/(\d{1,4})[x_](\d{1,4})(?:/|$)")
_SMALL_THUMB_MAX_PX = 120


def _is_small_zoom_thumbnail(lowered: str) -> bool:
    """Return whether a URL is a tiny square CDN ``zoom`` avatar/icon thumbnail."""
    match = _SMALL_ZOOM_THUMB_RE.search(lowered)
    if match is None:
        return False
    width, height = int(match.group(1)), int(match.group(2))
    return width <= _SMALL_THUMB_MAX_PX and height <= _SMALL_THUMB_MAX_PX


def is_content_image(url: str) -> bool:
    """Return whether a URL looks like a real article photo, not site chrome.

    Filters out social/share icons, logos, avatars, badges, tracking pixels, and
    vector/animation assets (``.svg``/``.gif``) that outlets embed as page
    furniture, so only genuine article images are shown. Pure string logic with
    no I/O, safe to call from both the extraction engine and the read layer.

    Args:
        url: An image URL (absolute or relative).

    Returns:
        True when the URL appears to be an article photo.
    """
    if not url:
        return False
    path = url.split("?", 1)[0].split("#", 1)[0]
    lowered = path.lower()
    _, _, ext = lowered.rpartition(".")
    if ext in NON_PHOTO_EXTENSIONS:
        return False
    if _AVATAR_CHROME_RE.search(lowered) and not _AVATAR_PHOTO_RE.search(lowered):
        return False
    if _is_small_zoom_thumbnail(lowered):
        return False
    return not any(token in lowered for token in JUNK_IMAGE_TOKENS)


def is_editorial_gif(url: str) -> bool:
    """Return whether a ``.gif`` URL is editorial clip media, not page chrome.

    Vietnamese VCCorp outlets (Soha, Kenh14, CafeF, GenK) embed short CCTV /
    clip footage in the article body as an animated ``.gif`` inside a
    ``<figure class="GifPhoto">``. These animated clips are genuine article
    media (the reader perceives them as the article's video), but
    :func:`is_content_image` rejects every ``.gif`` as decoration (spacers,
    ``1x1.gif`` tracking pixels, icons). This re-admits a ``.gif`` only when it
    is a real ``.gif`` file and is not flagged by the junk-token rules, so the
    editorial clip is surfaced while spacers/pixels/icons stay excluded. Pure
    string logic with no I/O, shared by the extraction engine and read layer so
    both apply the identical rule.

    Args:
        url: An image URL (absolute or relative).

    Returns:
        True when the URL is an editorial animated-GIF clip.
    """
    if not url:
        return False
    lowered = url.split("?", 1)[0].split("#", 1)[0].lower()
    if not lowered.endswith(".gif"):
        return False
    if _AVATAR_CHROME_RE.search(lowered) and not _AVATAR_PHOTO_RE.search(lowered):
        return False
    return not any(token in lowered for token in JUNK_IMAGE_TOKENS)
