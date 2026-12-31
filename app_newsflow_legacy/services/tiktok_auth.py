"""TikTok account authentication/session helpers."""

from __future__ import annotations

import json
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app_newsflow_legacy.core.constants import TikTokAccountStatus

__all__ = ["TikTokAuthService", "TikTokSession"]

@dataclass(frozen=True)
class TikTokSession:
    """Normalized TikTok session data stored per account."""

    sessionid: str | None = None
    cookies: list[dict[str, Any]] | None = None
    storage_state_path: str | None = None

    def to_json(self) -> str:
        """Serialize the session for SQLite storage."""
        return json.dumps(
            {
                "sessionid": self.sessionid,
                "cookies": self.cookies or [],
                "storage_state_path": self.storage_state_path,
            },
            ensure_ascii=False,
        )

    @classmethod
    def from_json(cls, value: str | None) -> TikTokSession:
        """Deserialize a stored session blob."""
        if not value:
            return cls()
        try:
            data = json.loads(value)
        except json.JSONDecodeError:
            return cls(sessionid=value.strip() or None)
        if not isinstance(data, dict):
            return cls()
        cookies = data.get("cookies")
        return cls(
            sessionid=str(data.get("sessionid") or "").strip() or None,
            cookies=cookies if isinstance(cookies, list) else None,
            storage_state_path=str(data.get("storage_state_path") or "").strip() or None,
        )

class TikTokAuthService:
    """Parse and validate TikTok cookie/session inputs."""

    def import_cookies(self, path: str | Path) -> TikTokSession:
        """Import cookies from ``cookies.json`` or Netscape ``cookies.txt``."""
        source = Path(path)
        storage_state_path: str | None = None
        
        content = source.read_text(encoding="utf-8").strip()
        is_json = content.startswith('[') or content.startswith('{')
        
        if source.suffix.lower() == ".json" or is_json:
            import json
            try:
                raw = json.loads(content)
                if isinstance(raw, dict) and isinstance(raw.get("cookies"), list):
                    storage_state_path = str(source)
                    raw = raw["cookies"]
                if not isinstance(raw, list):
                    raise ValueError("TikTok cookies JSON must be a list or storage-state object.")
                cookies = [cookie for cookie in raw if isinstance(cookie, dict)]
            except json.JSONDecodeError:
                if not is_json:
                    cookies = self._parse_netscape_cookies(source)
                    if not cookies:
                        cookies = self._parse_cookie_header_cookies(source)
                else:
                    raise ValueError("Invalid JSON cookie file format.")
        else:
            cookies = self._parse_netscape_cookies(source)
            if not cookies:
                cookies = self._parse_cookie_header_cookies(source)
        sessionid = self._sessionid_from_cookies(cookies)
        return TikTokSession(
            sessionid=sessionid,
            cookies=cookies,
            storage_state_path=storage_state_path,
        )

    def from_sessionid(self, sessionid: str) -> TikTokSession:
        """Create a session from a raw TikTok ``sessionid`` value."""
        clean = sessionid.strip()
        if not clean:
            raise ValueError("sessionid must not be empty.")
            
        if "=" in clean and ";" in clean:
            cookies: list[dict[str, Any]] = []
            normalized = clean.replace("\r", "\n").replace("\n", ";")
            if normalized.lower().startswith("cookie:"):
                normalized = normalized.split(":", 1)[1]
            ignored = {"domain", "expires", "httponly", "max-age", "path", "samesite", "secure"}
            for part in normalized.split(";"):
                if "=" not in part:
                    continue
                name, value = part.split("=", 1)
                name = name.strip()
                value = value.strip().strip('"')
                if not name or name.lower() in ignored:
                    continue
                cookies.append({
                    "name": name,
                    "value": value,
                    "domain": ".tiktok.com",
                    "path": "/",
                })
            actual_sessionid = self._sessionid_from_cookies(cookies)
            return TikTokSession(sessionid=actual_sessionid, cookies=cookies)
            
        return TikTokSession(sessionid=clean)

    def status_for_session(self, session: TikTokSession) -> TikTokAccountStatus:
        """Return a conservative local status for stored session data."""
        if self._session_cookie_expired(session.cookies):
            return TikTokAccountStatus.EXPIRED
        if session.sessionid or session.cookies or session.storage_state_path:
            return TikTokAccountStatus.LOGGED_IN
        return TikTokAccountStatus.UNKNOWN

    @staticmethod
    def _session_cookie_expired(cookies: list[dict[str, Any]] | None) -> bool:
        """Return whether the saved TikTok session cookie is past its expiry."""
        if not cookies:
            return False
        now_ts = int(datetime.now(UTC).timestamp())
        for cookie in cookies:
            if str(cookie.get("name") or "") != "sessionid":
                continue
            with suppress(TypeError, ValueError):
                expires = int(float(cookie.get("expires", 0) or 0))
                if expires > 0 and expires <= now_ts:
                    return True
        return False

    def _parse_netscape_cookies(self, path: Path) -> list[dict[str, Any]]:
        """Parse a Netscape cookie file into Playwright-style cookie dicts."""
        cookies: list[dict[str, Any]] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            clean = line.strip()
            if not clean or clean.startswith("#"):
                continue
            parts = clean.split("\t")
            if len(parts) < 7:
                continue
            domain, _flag, path_value, secure, expires, name, value = parts[:7]
            cookie: dict[str, Any] = {
                "domain": domain,
                "path": path_value,
                "name": name,
                "value": value,
                "secure": secure.upper() == "TRUE",
            }
            with suppress(ValueError):
                cookie["expires"] = int(expires)
            cookies.append(cookie)
        return cookies

    def _parse_cookie_header_cookies(self, path: Path) -> list[dict[str, Any]]:
        """Parse copied browser Cookie header text into cookie dicts."""
        cookies: list[dict[str, Any]] = []
        text = path.read_text(encoding="utf-8")
        normalized = text.replace("\r", "\n").replace("\n", ";")
        if normalized.lower().startswith("cookie:"):
            normalized = normalized.split(":", 1)[1]
        ignored = {
            "domain",
            "expires",
            "httponly",
            "max-age",
            "path",
            "samesite",
            "secure",
        }
        for part in normalized.split(";"):
            if "=" not in part:
                continue
            name, value = part.split("=", 1)
            name = name.strip()
            value = value.strip().strip('"')
            if not name or name.lower() in ignored:
                continue
            cookies.append(
                {
                    "domain": ".tiktok.com",
                    "path": "/",
                    "name": name,
                    "value": value,
                    "secure": True,
                }
            )
        return cookies

    @staticmethod
    def _sessionid_from_cookies(cookies: list[dict[str, Any]]) -> str | None:
        for cookie in cookies:
            if str(cookie.get("name") or "") == "sessionid":
                value = str(cookie.get("value") or "").strip()
                return value or None
        return None
