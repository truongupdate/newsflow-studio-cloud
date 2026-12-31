from __future__ import annotations

from pathlib import Path

from app._legacy_alias import alias_tree

alias_tree(
    __name__,
    "app_newsflow_legacy.ui.theme",
    Path(__file__).resolve().parents[3] / "app_newsflow_legacy" / "ui" / "theme",
)
