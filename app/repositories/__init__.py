from __future__ import annotations

from pathlib import Path

from app._legacy_alias import alias_tree

alias_tree(
    __name__,
    "app_newsflow_legacy.repositories",
    Path(__file__).resolve().parents[2] / "app_newsflow_legacy" / "repositories",
)
