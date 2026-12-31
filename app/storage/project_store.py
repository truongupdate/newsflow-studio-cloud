from __future__ import annotations

import hashlib
import json
from pathlib import Path

from app.config.paths import PROJECTS_DIR, ensure_runtime_dirs
from app.core.models.errors import ValidationError
from app.core.models.project import Project


class ProjectStore:
    def __init__(self, base_dir: Path = PROJECTS_DIR):
        ensure_runtime_dirs()
        self.base_dir = base_dir
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def default_path(self, project: Project) -> Path:
        safe_name = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in project.name).strip("_")
        return self.base_dir / f"{safe_name or project.project_id}.reviewphim.json"

    def save(self, project: Project, path: str | Path | None = None) -> Path:
        target = Path(path) if path else Path(project.project_path or self.default_path(project))
        target.parent.mkdir(parents=True, exist_ok=True)
        project.touch()
        target.write_text(json.dumps(project.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        project.project_path = str(target)
        return target

    def autosave(
        self,
        project: Project,
        *,
        path: str | Path | None = None,
        keep_backup: bool = True,
    ) -> Path | None:
        target = Path(path) if path else Path(project.project_path or self.default_path(project))
        autosave_path = self.autosave_path(target)
        autosave_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(project.to_dict(), ensure_ascii=False, indent=2)
        if autosave_path.exists():
            try:
                existing = autosave_path.read_text(encoding="utf-8")
            except Exception:
                existing = None
            if existing == payload:
                return None
            if keep_backup:
                self.backup_path(autosave_path).write_text(existing or "", encoding="utf-8")
        autosave_path.write_text(payload, encoding="utf-8")
        return autosave_path

    def load(self, path: str | Path) -> Project:
        target = Path(path)
        if not target.exists():
            raise ValidationError(f"File dự án không tồn tại: {target}")
        data = self.load_json(target)
        project = Project.from_dict(data)
        project.project_path = str(target)
        return project

    def load_with_recovery(self, path: str | Path) -> Project:
        target = Path(path)
        autosave = self.autosave_path(target)
        candidate = autosave if self.has_newer_autosave(target) else target
        try:
            project = self.load(candidate)
        except ValidationError:
            backup = self.backup_path(autosave)
            if candidate == autosave and backup.exists():
                data = self.load_json(backup)
                project = Project.from_dict(data)
                project.project_path = str(target)
                return project
            raise
        if candidate != target:
            project.project_path = str(target)
        return project

    def load_json(self, path: str | Path) -> dict:
        target = Path(path)
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValidationError(f"JSON dự án không hợp lệ: {target}") from exc
        if not isinstance(data, dict):
            raise ValidationError(f"Nội dung dự án không hợp lệ: {target}")
        return data

    def autosave_path(self, project_path: str | Path) -> Path:
        target = Path(project_path)
        digest = hashlib.sha1(str(target.resolve()).encode("utf-8")).hexdigest()[:12]
        return self.base_dir / ".autosave" / f"{target.stem}.{digest}.autosave.json"

    def backup_path(self, autosave_path: str | Path) -> Path:
        return Path(autosave_path).with_suffix(".bak")

    def has_newer_autosave(self, path: str | Path) -> bool:
        target = Path(path)
        autosave = self.autosave_path(target)
        return autosave.exists() and self._mtime_ns(autosave) > self._mtime_ns(target)

    def _mtime_ns(self, path: Path) -> int:
        if not path.exists():
            return -1
        return int(path.stat().st_mtime_ns)
