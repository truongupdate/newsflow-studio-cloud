from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from app.config.paths import CACHE_DIR, OUTPUTS_DIR, STORAGE_DIR, ensure_runtime_dirs
from app.core.stt_presets import DEFAULT_STT_PRESET

SETTINGS_PATH = STORAGE_DIR / "app_config.json"


@dataclass(slots=True)
class AppSettings:
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    output_dir: str = str(OUTPUTS_DIR)
    cache_dir: str = str(CACHE_DIR)
    asr_model: str = DEFAULT_STT_PRESET
    asr_device: str = "auto"
    ui_language: str = "vi"
    autosave_seconds: int = 60
    tts_provider: str = "melo"
    tts_parallelism: int = 2
    tts_batch_lines: int = 4
    tts_reuse_cache: bool = True
    # Dùng chữ ký nhanh (size+mtime+mẫu) cho cache nội bộ thay vì băm toàn bộ video.
    fast_cache_signature: bool = True
    default_dub_path: str = ""
    translation_provider: str = "google"
    ai_translation_base_url: str = "https://api.krouter.net/v1"
    ai_translation_model: str = "MMOStore-KRouter/cx/gpt-5.4"
    ai_translation_glossary: str = ""
    ai_translation_chunk_size: int = 30
    ai_translation_overlap: int = 4
    ai_translation_quality_check: bool = True
    ai_translation_timeout: int = 300
    recent_projects: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path = SETTINGS_PATH) -> AppSettings:
        ensure_runtime_dirs()
        if not path.exists():
            settings = cls()
            settings.save(path)
            return settings
        data = json.loads(path.read_text(encoding="utf-8"))
        known = {key: value for key, value in data.items() if key in cls.__dataclass_fields__}
        settings = cls(**known)
        Path(settings.output_dir).mkdir(parents=True, exist_ok=True)
        Path(settings.cache_dir).mkdir(parents=True, exist_ok=True)
        return settings

    def save(self, path: Path = SETTINGS_PATH) -> None:
        ensure_runtime_dirs()
        Path(self.output_dir).mkdir(parents=True, exist_ok=True)
        Path(self.cache_dir).mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")

    def update_recent_project(self, project_path: str, limit: int = 10) -> None:
        existing = [item for item in self.recent_projects if item != project_path]
        self.recent_projects = [project_path, *existing][:limit]

    def to_display_dict(self) -> dict[str, Any]:
        return asdict(self)
