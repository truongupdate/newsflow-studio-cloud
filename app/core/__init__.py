"""Core services, models, pipelines and workers.

ReviewPhim's local core modules stay first on the package path. The preserved
NewsFlow core package is appended only as a fallback for old AI News modules
that do not exist in ReviewPhim, such as ``app.core.constants``.
"""

from __future__ import annotations

from pathlib import Path

_LEGACY_CORE = Path(__file__).resolve().parents[2] / "app_newsflow_legacy" / "core"
if _LEGACY_CORE.is_dir():
    legacy_path = str(_LEGACY_CORE)
    if legacy_path not in __path__:
        __path__.append(legacy_path)
