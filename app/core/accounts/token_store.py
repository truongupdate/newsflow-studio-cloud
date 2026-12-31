from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from app.config.secrets import get_env_secret
from app.core.config import USER_HOME, _decode_secret, _encode_secret, ensure_app_dirs
from app.core.reup.models import normalize_platform

ACCOUNT_USER_DATA_DIR = USER_HOME / "accounts"
OAUTH_CREDENTIALS_PATH = ACCOUNT_USER_DATA_DIR / "oauth_credentials.json"


class AccountTokenStore:
    """Encrypt/decrypt OAuth secrets kept outside the repository."""

    def __init__(self, credentials_path: Path = OAUTH_CREDENTIALS_PATH):
        ensure_app_dirs()
        self.credentials_path = credentials_path
        self.credentials_path.parent.mkdir(parents=True, exist_ok=True)

    def encrypt(self, value: str) -> str:
        return _encode_secret(str(value or ""))

    def decrypt(self, value: str) -> str:
        return _decode_secret(str(value or ""))

    def save_credentials(self, platform: str, values: dict[str, str]) -> None:
        platform = normalize_platform(platform)
        data = self._read_credentials()
        current = data.get(platform, {}) if isinstance(data.get(platform), dict) else {}
        for key, value in values.items():
            if value:
                current[key] = _encode_secret(str(value))
        data[platform] = current
        self._write_credentials(data)

    def load_credentials(self, platform: str) -> dict[str, str]:
        platform = normalize_platform(platform)
        stored = self._read_credentials().get(platform, {})
        if not isinstance(stored, dict):
            stored = {}
        decoded = {str(key): _decode_secret(str(value)) for key, value in stored.items()}
        env_values = self._env_credentials(platform)
        return {**decoded, **{key: value for key, value in env_values.items() if value}}

    def _env_credentials(self, platform: str) -> dict[str, str]:
        if platform == "youtube":
            return {
                "client_id": get_env_secret("YOUTUBE_CLIENT_ID", "").strip(),
                "client_secret": get_env_secret("YOUTUBE_CLIENT_SECRET", "").strip(),
            }
        if platform == "facebook-reels":
            return {
                "app_id": get_env_secret("FACEBOOK_APP_ID", "").strip(),
                "app_secret": get_env_secret("FACEBOOK_APP_SECRET", "").strip(),
                "graph_version": get_env_secret("FACEBOOK_GRAPH_VERSION", "").strip(),
            }
        if platform == "tiktok":
            return {
                "client_key": get_env_secret("TIKTOK_CLIENT_KEY", "").strip(),
                "client_secret": get_env_secret("TIKTOK_CLIENT_SECRET", "").strip(),
            }
        return {}

    def _read_credentials(self) -> dict[str, Any]:
        if not self.credentials_path.exists():
            return {}
        try:
            return json.loads(self.credentials_path.read_text(encoding="utf-8") or "{}")
        except Exception:
            return {}

    def _write_credentials(self, data: dict[str, Any]) -> None:
        self.credentials_path.parent.mkdir(parents=True, exist_ok=True)
        self.credentials_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(self.credentials_path, 0o600)
        except OSError:
            pass
