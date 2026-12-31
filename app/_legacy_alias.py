"""Helpers for aliasing NewsFlow legacy modules under the public app namespace."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path


def set_parent_attr(name: str, module: object) -> None:
    parent_name, _, child_name = name.rpartition(".")
    if not parent_name:
        return
    parent = sys.modules.get(parent_name)
    if parent is not None:
        setattr(parent, child_name, module)


def alias_module(name: str, target: str) -> object:
    module = importlib.import_module(target)
    sys.modules[name] = module
    set_parent_attr(name, module)
    return module


def alias_tree(name: str, target: str, root: Path) -> object:
    package = alias_module(name, target)
    if not root.is_dir():
        return package
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" in path.parts or "migrations" in path.parts:
            continue
        relative = path.relative_to(root)
        parts = list(relative.with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        if not parts:
            continue
        suffix = ".".join(parts)
        alias_module(f"{name}.{suffix}", f"{target}.{suffix}")
    return package
