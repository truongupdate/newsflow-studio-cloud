from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from app.core.config import USER_HOME, _decode_secret, _encode_secret, ensure_app_dirs
from app.core.reup.models import normalize_platform

REUP_USER_DATA_DIR = USER_HOME / "reup" / "user_data"
TOKEN_STORE_PATH = REUP_USER_DATA_DIR / "accounts.json"


class TokenVault:
    """Small encrypted local token store for platform OAuth/API credentials.

    Tokens are intentionally kept outside the repository under the app user data
    folder. Values are encoded with the same per-user key as the existing app
    config secret store, so source code and SQLite exports do not contain raw
    credentials.
    """

    def __init__(self, path: Path = TOKEN_STORE_PATH):
        ensure_app_dirs()
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def list_accounts(self, platform: str) -> list[str]:
        data = self._read()
        platform_data = data.get(normalize_platform(platform), {})
        if not isinstance(platform_data, dict):
            return []
        return sorted(str(key) for key in platform_data)

    def load_account(self, platform: str, account_id: str = "default") -> dict[str, Any]:
        data = self._read()
        item = data.get(normalize_platform(platform), {}).get(account_id or "default", {})
        encoded = item.get("encoded") if isinstance(item, dict) else ""
        if not encoded:
            return {}
        try:
            return json.loads(_decode_secret(str(encoded)) or "{}")
        except Exception:
            return {}

    def save_account(self, platform: str, account_id: str, payload: dict[str, Any]) -> None:
        data = self._read()
        key = normalize_platform(platform)
        account_key = account_id or "default"
        data.setdefault(key, {})
        payload = dict(payload)
        payload["updated_at"] = time.time()
        data[key][account_key] = {"encoded": _encode_secret(json.dumps(payload, ensure_ascii=False))}
        self._write(data)

    def delete_account(self, platform: str, account_id: str) -> None:
        data = self._read()
        platform_data = data.get(normalize_platform(platform), {})
        if isinstance(platform_data, dict):
            platform_data.pop(account_id or "default", None)
            self._write(data)

    def _read(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            return json.loads(self.path.read_text(encoding="utf-8") or "{}")
        except Exception:
            return {}

    def _write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass
