"""Bridge between the managed-account vault and the publishers.

The publishers in :mod:`app.services.auto_publish.publishers` originally read
credentials from environment variables. The Account / Channel manager tabs save
tokens in a different place — encrypted in :class:`TokenVault`
(``~/.ai_video_factory_pro/reup/user_data/accounts.json``) plus, for YouTube,
the on-disk ``tokens/youtube_<channel_id>.json`` produced by the OAuth flow.

This module collects a flat ``dict`` of credentials per platform from those
stores so the pipeline can publish using the same accounts the user manages in
the UI, without forcing them to also set env vars.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def _project_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _try_vault() -> Any | None:
    try:
        from app.core.reup.token_store import TokenVault
        return TokenVault()
    except Exception:
        logger.debug("TokenVault unavailable", exc_info=True)
        return None


def _clean_account_id(account_id: str | None) -> str:
    return str(account_id or "").strip()


def _strip_platform_prefix(account_id: str | None, *platforms: str) -> str:
    text = _clean_account_id(account_id)
    lowered = text.lower()
    for platform in platforms:
        prefix = f"{platform.lower()}:"
        if lowered.startswith(prefix):
            return text.split(":", 1)[1].strip()
    return text


def _account_id_candidates(account_id: str | None, *platforms: str) -> list[str]:
    candidates: list[str] = []
    for value in (
        _clean_account_id(account_id),
        _strip_platform_prefix(account_id, *platforms),
    ):
        if value and value not in candidates:
            candidates.append(value)
    return candidates


def _resolve_vault_account(
    vault: Any,
    platform: str,
    account_id: str | None,
    *,
    prefixes: tuple[str, ...] = (),
) -> str | None:
    """Resolve a vault key for a requested account without unsafe fallback."""
    try:
        accounts = vault.list_accounts(platform) or []
    except Exception:
        logger.debug("TokenVault.list_accounts(%s) failed", platform, exc_info=True)
        return None

    if not accounts:
        return None

    requested = _clean_account_id(account_id)
    if not requested:
        return accounts[0]

    aliases = prefixes or (platform,)
    wanted = _account_id_candidates(requested, *aliases)
    wanted_lower = {item.lower() for item in wanted}

    for candidate in wanted:
        if candidate in accounts:
            return candidate

    identity_keys = (
        "id",
        "account_id",
        "public_id",
        "channel_id",
        "page_id",
        "open_id",
        "username",
        "display_name",
    )
    for candidate in accounts:
        try:
            payload = vault.load_account(platform, candidate) or {}
        except Exception:
            logger.debug(
                "TokenVault.load_account(%s, %s) failed",
                platform,
                candidate,
                exc_info=True,
            )
            payload = {}

        values = _account_id_candidates(str(candidate), *aliases)
        for key in identity_keys:
            raw = payload.get(key)
            values.extend(_account_id_candidates(str(raw), *aliases))

        if any(value.lower() in wanted_lower for value in values if value):
            return candidate

    return None


def load_youtube_credentials(account_id: str | None = None) -> dict[str, Any]:
    """Return ``{credentials_path, client_secrets, channel_id}`` for YouTube.

    Resolution order:
    1. Vault entry under platform=``youtube``, account_id=``account_id`` (or
       first one if not given) → uses its ``oauth_tokens_path`` if present.
    2. Otherwise, scan ``<repo>/tokens/youtube_*.json`` and return the first
       file (these are full ``Credentials.to_json()`` payloads with refresh
       tokens — what the YouTubePublisher needs).
    """
    result: dict[str, Any] = {}
    requested = _clean_account_id(account_id)
    vault = _try_vault()
    if vault is not None:
        target = _resolve_vault_account(vault, "youtube", requested, prefixes=("youtube",))
        if target:
            payload = vault.load_account("youtube", target) or {}
            tokens_path = payload.get("oauth_tokens_path") or ""
            if tokens_path and Path(tokens_path).exists():
                result["credentials_path"] = str(tokens_path)
            result["channel_id"] = str(payload.get("channel_id") or target)
            for key in ("client_id", "client_secret"):
                if payload.get(key):
                    result[key] = str(payload[key])

    if "credentials_path" not in result:
        tokens_dir = _project_root() / "tokens"
        if tokens_dir.is_dir():
            preferred = None
            if requested:
                for candidate in _account_id_candidates(requested, "youtube"):
                    path = tokens_dir / f"youtube_{candidate}.json"
                    if path.exists():
                        preferred = path
                        result["credentials_path"] = str(path)
                        result.setdefault("channel_id", candidate)
                        break
            if not requested and preferred is None:
                for path in sorted(tokens_dir.glob("youtube_*.json")):
                    result["credentials_path"] = str(path)
                    result.setdefault("channel_id", path.stem.split("_", 1)[-1])
                    break
    return result


def load_facebook_credentials(account_id: str | None = None) -> dict[str, Any]:
    """Return ``{access_token, page_id}`` for the configured Facebook page.

    Checks TokenVault under both ``facebook-reels`` and ``facebook`` keys, and
    falls back to AccountManager's encrypted token store so pages added from
    either the desktop manager or the Web Social Hub resolve reliably.
    """
    result: dict[str, Any] = {}
    vault = _try_vault()
    if vault is not None:
        for vault_plat in ("facebook-reels", "facebook"):
            target = _resolve_vault_account(
                vault,
                vault_plat,
                account_id,
                prefixes=("facebook-reels", "facebook"),
            )
            if not target:
                continue
            payload = vault.load_account(vault_plat, target) or {}
            token = (
                payload.get("page_access_token")
                or payload.get("access_token")
                or ""
            )
            page_id = (
                payload.get("page_id")
                or payload.get("account_id")
                or (target.split(":", 1)[-1] if ":" in target else target)
            )
            if token and page_id:
                result["access_token"] = str(token)
                result["page_id"] = str(page_id)
                return result

    # Fallback: check AccountManager token_store if populated
    try:
        from app.core.accounts.account_manager import AccountManager

        mgr = AccountManager()
        wanted = {c.lower() for c in _account_id_candidates(account_id, "facebook-reels", "facebook")}
        for plat in ("facebook-reels", "facebook"):
            for acc in mgr.list_accounts(plat) or []:
                cands = {
                    str(v).strip().lower()
                    for v in (acc.id, acc.account_id, acc.page_id, acc.display_name)
                    if v
                }
                if wanted and not (wanted & cands):
                    continue
                creds = mgr.load_credentials(acc.id) or {}
                token = creds.get("page_access_token") or creds.get("access_token") or ""
                pid = creds.get("page_id") or acc.page_id or acc.account_id or ""
                if token and pid:
                    return {"access_token": str(token), "page_id": str(pid)}
    except Exception:
        logger.debug("AccountManager facebook credential lookup failed", exc_info=True)
    return result


def load_tiktok_credentials(account_id: str | None = None) -> dict[str, Any]:
    """Resolve TikTok credentials for a given account.

    Two distinct auth flows live side by side and Auto Publish must support both,
    because the user can choose either path in the dialog:

    * **Content Posting API (OAuth)** — if a vault entry exposes a
      ``user_access_token`` / ``access_token`` we return ``{access_token, open_id}``
      and the publisher uploads via the public HTTP API.
    * **Browser-based (cookie + Playwright)** — the "Quản lý TikTok" tab logs in
      with a real browser and writes the session into ``data/newsflow.db`` table
      ``tiktok_accounts``. There is **no** OAuth token in this flow. We surface
      the SQLite row's ``session_data`` / ``cookies_path`` / ``storage_state_path``
      / ``profile_key`` so the publisher can drive the same Playwright uploader
      (``TikTokUploaderClient``) the manager tab uses.

    The dict returned therefore contains either the OAuth keys, the browser
    session keys, or both. ``TikTokPublisher`` decides which flow to take based
    on what's present.
    """
    result: dict[str, Any] = {}

    # 1) OAuth via TokenVault (legacy / Content Posting API).
    vault = _try_vault()
    if vault is not None:
        target = _resolve_vault_account(
            vault,
            "tiktok",
            account_id,
            prefixes=("tiktok",),
        )
        if target:
            try:
                payload = vault.load_account("tiktok", target) or {}
            except Exception:
                logger.debug("TokenVault.load_account failed", exc_info=True)
                payload = {}
            token = (
                payload.get("user_access_token")
                or payload.get("access_token")
                or ""
            )
            if token:
                result["access_token"] = str(token)
                if payload.get("open_id"):
                    result["open_id"] = str(payload["open_id"])

    # 2) Browser-based session from data/newsflow.db -> tiktok_accounts table.
    # Match by ``username`` since that's what the dialog persists as
    # ``account_id``/``public_id`` for TikTok rows (see
    # ``_merge_legacy_tiktok_accounts``).
    browser = _load_tiktok_browser_session(account_id)
    if browser:
        # Don't overwrite OAuth data if it was already present.
        for key, value in browser.items():
            result.setdefault(key, value)

    return result


def _load_tiktok_browser_session(account_id: str | None) -> dict[str, Any]:
    """Read TikTok cookie/session data for ``account_id`` from sqlite.

    Returns a dict with any of: ``session_data`` (raw JSON blob the
    ``TikTokSession.from_json`` parser understands), ``cookies_path``,
    ``storage_state_path``, ``profile_key``, ``proxy``. Empty dict when no row
    matches or sqlite is unavailable.
    """
    import sqlite3

    candidates = [
        _project_root() / "data" / "newsflow.db",
        Path.cwd() / "data" / "newsflow.db",
    ]
    db_path = next((p for p in candidates if p.exists()), None)
    if db_path is None:
        return {}

    wanted = (account_id or "").strip()
    # Strip the ``tiktok:`` prefix if the caller passed the full ``platform:id``
    # form used internally by ``account_db_id``.
    if wanted.lower().startswith("tiktok:"):
        wanted = wanted.split(":", 1)[1]

    try:
        conn = sqlite3.connect(str(db_path))
        try:
            conn.row_factory = sqlite3.Row
            row = None
            if wanted:
                row = conn.execute(
                    "SELECT username, session_data, cookies_path, storage_state_path, "
                    "       profile_key, proxy "
                    "FROM tiktok_accounts "
                    "WHERE COALESCE(status, '') != 'deleted' "
                    "  AND (username = ? OR display_name = ? OR CAST(id AS TEXT) = ?) "
                    "LIMIT 1",
                    (wanted, wanted, wanted),
                ).fetchone()
            if row is None and not wanted:
                # Fallback: pick the first non-deleted account so legacy callers
                # without a pinned account_id keep working.
                row = conn.execute(
                    "SELECT username, session_data, cookies_path, storage_state_path, "
                    "       profile_key, proxy "
                    "FROM tiktok_accounts "
                    "WHERE COALESCE(status, '') != 'deleted' "
                    "ORDER BY id LIMIT 1"
                ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        logger.warning("TikTok session lookup failed (%s): %s", db_path, exc)
        return {}

    if row is None:
        return {}

    out: dict[str, Any] = {}
    row_keys = set(row.keys())  # type: ignore[union-attr]
    for key in ("session_data", "cookies_path", "storage_state_path", "profile_key", "proxy"):
        value = row[key] if key in row_keys else None  # type: ignore[union-attr]
        if value:
            out[key] = str(value)
    if row["username"]:
        out["username"] = str(row["username"])
    return out


def load_credentials(platform: str, account_id: str | None = None) -> dict[str, Any]:
    p = (platform or "").lower()
    if p == "youtube":
        return load_youtube_credentials(account_id)
    if p in ("facebook", "facebook-reels"):
        return load_facebook_credentials(account_id)
    if p == "tiktok":
        return load_tiktok_credentials(account_id)
    return {}
