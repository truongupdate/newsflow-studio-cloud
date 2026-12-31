"""Authentication strategies and credential storage for Postiz.

Postiz accepts an API key **or** an OAuth2 token (``pos_...``), both passed
verbatim in the ``Authorization`` header — *without* a ``Bearer`` prefix. The
credential store reuses the app's existing ``.env`` secret helpers (atomic write,
owner-only perms) so we add no new secret mechanism.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from app.config.secrets import get_env_secret, set_env_secret

# Default endpoints (Postiz Cloud). Self-host overrides via the credential store.
DEFAULT_BASE_URL = "https://api.postiz.com/public/v1"
DEFAULT_FRONTEND_URL = "https://platform.postiz.com"
DEFAULT_BACKEND_URL = "https://api.postiz.com"

# .env keys.
ENV_API_KEY = "POSTIZ_API_KEY"
ENV_OAUTH_TOKEN = "POSTIZ_OAUTH_TOKEN"  # noqa: S105 - env var name, not a secret
ENV_CLIENT_ID = "POSTIZ_CLIENT_ID"
ENV_CLIENT_SECRET = "POSTIZ_CLIENT_SECRET"  # noqa: S105 - env var name, not a secret
ENV_BASE_URL = "POSTIZ_BASE_URL"
ENV_FRONTEND_URL = "POSTIZ_FRONTEND_URL"
ENV_BACKEND_URL = "POSTIZ_BACKEND_URL"


def mask_secret(value: str | None) -> str:
    """Mask a secret for display/logging — never reveal the full value."""
    if not value:
        return ""
    text = str(value)
    if len(text) <= 4:
        return "***"
    return f"{text[:2]}***{text[-2:]}"


class PostizAuth(ABC):
    """Strategy that injects the Authorization header."""

    @abstractmethod
    def auth_header(self) -> dict[str, str]: ...

    @property
    @abstractmethod
    def token(self) -> str: ...


class ApiKeyAuth(PostizAuth):
    def __init__(self, api_key: str) -> None:
        self._api_key = (api_key or "").strip()

    @property
    def token(self) -> str:
        return self._api_key

    def auth_header(self) -> dict[str, str]:
        # Verbatim, no "Bearer" prefix (R1.6).
        return {"Authorization": self._api_key}


class OAuth2Auth(PostizAuth):
    def __init__(self, access_token: str) -> None:
        self._token = (access_token or "").strip()

    @property
    def token(self) -> str:
        return self._token

    def auth_header(self) -> dict[str, str]:
        return {"Authorization": self._token}


@dataclass(slots=True)
class PostizCredentials:
    api_key: str = ""
    oauth_token: str = ""
    client_id: str = ""
    client_secret: str = ""
    base_url: str = DEFAULT_BASE_URL
    frontend_url: str = DEFAULT_FRONTEND_URL
    backend_url: str = DEFAULT_BACKEND_URL

    @property
    def has_credential(self) -> bool:
        return bool(self.oauth_token or self.api_key)

    def build_auth(self) -> PostizAuth:
        """Prefer OAuth token when present, else API key."""
        if self.oauth_token:
            return OAuth2Auth(self.oauth_token)
        return ApiKeyAuth(self.api_key)

    def masked(self) -> dict[str, str]:
        return {
            "api_key": mask_secret(self.api_key),
            "oauth_token": mask_secret(self.oauth_token),
            "client_id": self.client_id,
            "client_secret": mask_secret(self.client_secret),
            "base_url": self.base_url,
            "frontend_url": self.frontend_url,
            "backend_url": self.backend_url,
        }


class PostizCredentialStore:
    """Persists Postiz credentials in the app's ``.env`` (encrypted-at-rest perms)."""

    def __init__(self, env_path: Path | None = None) -> None:
        # Allows tests to point at a throwaway .env without touching the real one.
        self._env_path = env_path

    def _get(self, name: str, default: str = "") -> str:
        if self._env_path is not None:
            from dotenv import dotenv_values

            values = dotenv_values(self._env_path)
            return (values.get(name) or default).strip()
        return get_env_secret(name, default).strip()

    def _set(self, name: str, value: str) -> None:
        if self._env_path is not None:
            set_env_secret(name, value, path=self._env_path)
        else:
            set_env_secret(name, value)

    def load(self) -> PostizCredentials:
        return PostizCredentials(
            api_key=self._get(ENV_API_KEY),
            oauth_token=self._get(ENV_OAUTH_TOKEN),
            client_id=self._get(ENV_CLIENT_ID),
            client_secret=self._get(ENV_CLIENT_SECRET),
            base_url=self._get(ENV_BASE_URL) or DEFAULT_BASE_URL,
            frontend_url=self._get(ENV_FRONTEND_URL) or DEFAULT_FRONTEND_URL,
            backend_url=self._get(ENV_BACKEND_URL) or DEFAULT_BACKEND_URL,
        )

    def save(self, creds: PostizCredentials) -> None:
        self._set(ENV_API_KEY, creds.api_key or "")
        self._set(ENV_OAUTH_TOKEN, creds.oauth_token or "")
        self._set(ENV_CLIENT_ID, creds.client_id or "")
        self._set(ENV_CLIENT_SECRET, creds.client_secret or "")
        if creds.base_url:
            self._set(ENV_BASE_URL, creds.base_url)
        if creds.frontend_url:
            self._set(ENV_FRONTEND_URL, creds.frontend_url)
        if creds.backend_url:
            self._set(ENV_BACKEND_URL, creds.backend_url)

    def save_api_key(self, api_key: str, *, base_url: str = "") -> None:
        creds = self.load()
        creds.api_key = (api_key or "").strip()
        if base_url:
            creds.base_url = base_url.strip()
        self.save(creds)

    def save_oauth_token(self, token: str) -> None:
        creds = self.load()
        creds.oauth_token = (token or "").strip()
        self.save(creds)

    def clear(self) -> None:
        """Remove stored credentials (disconnect)."""
        for key in (ENV_API_KEY, ENV_OAUTH_TOKEN, ENV_CLIENT_SECRET):
            self._set(key, "")
