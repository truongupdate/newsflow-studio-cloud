"""Reusable UI widgets with NewsFlow compatibility imports."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

_LOCAL_WIDGETS = {
    path.stem
    for path in Path(__file__).resolve().parent.glob("*.py")
    if path.name != "__init__.py"
}

_LEGACY_WIDGETS = (
    Path(__file__).resolve().parents[3]
    / "app_newsflow_legacy"
    / "ui"
    / "widgets"
)
if _LEGACY_WIDGETS.is_dir():
    legacy_path = str(_LEGACY_WIDGETS)
    if legacy_path not in __path__:
        __path__.append(legacy_path)
    for _path in _LEGACY_WIDGETS.glob("*.py"):
        if _path.name == "__init__.py":
            continue
        _name = _path.stem
        if _name in _LOCAL_WIDGETS:
            continue
        _module = importlib.import_module(f"app_newsflow_legacy.ui.widgets.{_name}")
        sys.modules.setdefault(f"{__name__}.{_name}", _module)
        globals()[_name] = _module
