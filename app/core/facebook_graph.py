from __future__ import annotations

import re

FACEBOOK_GRAPH_VERSION = "v25.0"
_GRAPH_VERSION_RE = re.compile(r"^v(?P<major>\d+)\.(?P<minor>\d+)$")


def normalize_facebook_graph_version(value: object = "") -> str:
    """Upgrade legacy Facebook Graph versions while preserving newer versions."""

    version = str(value or "").strip()
    match = _GRAPH_VERSION_RE.fullmatch(version)
    if match is None or int(match.group("major")) < 25:
        return FACEBOOK_GRAPH_VERSION
    return version
