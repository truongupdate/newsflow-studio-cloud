from __future__ import annotations

import os
import stat
from pathlib import Path

from dotenv import load_dotenv

from app.config.paths import PROJECT_ROOT

ENV_PATH = PROJECT_ROOT / ".env"


def get_env_secret(name: str, default: str = "") -> str:
    # override=True so the .env file remains the source of truth for secrets:
    # when a key is rotated (via the Settings UI calling set_env_secret, or by
    # editing the file), callers must observe the new value rather than a stale
    # value cached in os.environ from an earlier load.
    load_dotenv(ENV_PATH, override=True)
    return os.getenv(name, default)


def set_env_secret(name: str, value: str, path: Path = ENV_PATH) -> None:
    """Upsert ``name=value`` into a dotenv file safely.

    Writes atomically (temp file + ``os.replace``) so a crash mid-write cannot
    truncate the secrets file, and tightens file permissions to owner-only since
    the file stores credentials.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    new_line = f'{name}="{escaped}"'
    replaced = False
    updated: list[str] = []
    for line in lines:
        # Match the exact key, ignoring leading whitespace, so partial-prefix keys
        # (e.g. API_KEY vs API_KEY_SECRET) are never accidentally overwritten.
        if line.lstrip().split("=", 1)[0].strip() == name:
            if not replaced:
                updated.append(new_line)
                replaced = True
            # Drop any duplicate occurrences of the same key.
            continue
        updated.append(line)
    if not replaced:
        updated.append(new_line)

    content = "\n".join(updated).rstrip() + "\n"
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    os.replace(tmp_path, path)
    _restrict_permissions(path)
    os.environ[name] = value


def _restrict_permissions(path: Path) -> None:
    """Best-effort tighten secret-file permissions to owner read/write only."""
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        # On some platforms/filesystems chmod is unsupported; ignore.
        pass
