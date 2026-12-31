from __future__ import annotations

from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = APP_DIR.parent
STORAGE_DIR = APP_DIR / "storage"
PROJECTS_DIR = STORAGE_DIR / "projects"
PRESETS_DIR = STORAGE_DIR / "presets"
CACHE_DIR = STORAGE_DIR / "cache"
LOGS_DIR = STORAGE_DIR / "logs"
OUTPUTS_DIR = PROJECT_ROOT / "outputs"


def ensure_runtime_dirs() -> None:
    """Create writable runtime folders used by the desktop app."""
    for path in (STORAGE_DIR, PROJECTS_DIR, PRESETS_DIR, CACHE_DIR, LOGS_DIR, OUTPUTS_DIR):
        path.mkdir(parents=True, exist_ok=True)
