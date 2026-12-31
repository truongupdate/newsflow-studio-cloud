"""ReviewPhim desktop video workflow application.

The previous NewsFlow app package is preserved as ``app_newsflow_legacy``.
Only unresolved ``app.*`` imports fall back to that package path; local
ReviewPhim modules such as ``app.ui`` and ``app.core`` remain authoritative.
"""

from __future__ import annotations

from pathlib import Path

_LEGACY_APP = Path(__file__).resolve().parents[1] / "app_newsflow_legacy"
if _LEGACY_APP.is_dir():
    legacy_path = str(_LEGACY_APP)
    if legacy_path not in __path__:
        __path__.append(legacy_path)

__all__ = ["__version__"]

__version__ = "0.1.0"
