from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.config.paths import PRESETS_DIR, ensure_runtime_dirs


class PresetStore:
    def __init__(self, base_dir: Path = PRESETS_DIR):
        ensure_runtime_dirs()
        self.base_dir = base_dir
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def save(self, name: str, data: dict[str, Any]) -> Path:
        target = self.base_dir / f"{name}.json"
        target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return target

    def load(self, name: str) -> dict[str, Any]:
        return json.loads((self.base_dir / f"{name}.json").read_text(encoding="utf-8"))

    def list_presets(self) -> list[str]:
        return sorted(path.stem for path in self.base_dir.glob("*.json"))
