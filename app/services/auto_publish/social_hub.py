"""Unified Social Account Hub (YouTube, Facebook, TikTok) for Web & Auto-Publish.

Discovers, verifies live API credentials, connects new pages/channels/sessions,
syncs Auto Publish account selection, and publishes rendered MP4s directly via
YouTubePublisher, FacebookPublisher, and TikTokPublisher.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from app.services.auto_publish.account_loader import (
    load_facebook_credentials,
    load_tiktok_credentials,
    load_youtube_credentials,
)
from app.services.auto_publish.publishers import (
    FacebookPublisher,
    TikTokPublisher,
    YouTubePublisher,
)
from app.services.auto_publish.settings_store import (
    AutoPublishSettings,
    AutoPublishSettingsStore,
)

logger = logging.getLogger(__name__)
ROOT_DIR = Path(__file__).resolve().parents[3]
GRAPH_API_BASE = "https://graph.facebook.com/v21.0"


def _get_vault() -> Any | None:
    try:
        from app.core.reup.token_store import TokenVault

        return TokenVault()
    except Exception:
        logger.debug("TokenVault unavailable", exc_info=True)
        return None


def _norm_plat(platform: str) -> str:
    p = (platform or "").strip().lower()
    if p in {"fb", "facebook", "facebook-reels"}:
        return "facebook"
    if p in {"yt", "ytb", "youtube"}:
        return "youtube"
    if p in {"tt", "tiktok"}:
        return "tiktok"
    return p


def _enabled_account_keys() -> set[tuple[str, str]]:
    try:
        settings = AutoPublishSettingsStore().load().to_dict()
        raw = (settings.get("schedule") or {}).get("accounts") or []
    except Exception:
        return set()
    keys: set[tuple[str, str]] = set()
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        plat = _norm_plat(str(entry.get("platform") or ""))
        acc_id = str(entry.get("account_id") or entry.get("public_id") or entry.get("id") or "").strip()
        if plat and acc_id:
            keys.add((plat, acc_id))
    return keys


def _tiktok_db_path() -> Path:
    for cand in (ROOT_DIR / "data" / "newsflow.db", Path.cwd() / "data" / "newsflow.db"):
        if cand.exists():
            return cand
    return ROOT_DIR / "data" / "newsflow.db"


def list_all_social_accounts() -> dict[str, list[dict[str, Any]]]:
    """Return every discovered YouTube, Facebook, and TikTok account with auth readiness."""
    enabled_keys = _enabled_account_keys()
    vault = _get_vault()
    out: dict[str, list[dict[str, Any]]] = {"youtube": [], "facebook": [], "tiktok": []}

    # --- 1. YouTube (TokenVault + tokens/youtube_*.json) ---
    yt_seen: set[str] = set()
    for vid in (vault.list_accounts("youtube") or []) if vault else []:
        payload = vault.load_account("youtube", vid) or {}
        ch_id = str(payload.get("channel_id") or vid).strip()
        if not ch_id or ch_id in yt_seen:
            continue
        yt_seen.add(ch_id)
        creds = load_youtube_credentials(ch_id)
        out["youtube"].append(
            {
                "platform": "youtube",
                "account_id": ch_id,
                "display_name": str(payload.get("display_name") or ch_id),
                "auth_mode": "OAuth 2.0",
                "has_credentials": bool(creds.get("credentials_path")),
                "enabled": ("youtube", ch_id) in enabled_keys,
                "source": "vault",
            }
        )
    tokens_dir = ROOT_DIR / "tokens"
    if tokens_dir.is_dir():
        for path in sorted(tokens_dir.glob("youtube_*.json")):
            ch_id = path.stem.split("_", 1)[-1].strip()
            if not ch_id or ch_id in yt_seen:
                continue
            yt_seen.add(ch_id)
            out["youtube"].append(
                {
                    "platform": "youtube",
                    "account_id": ch_id,
                    "display_name": ch_id,
                    "auth_mode": "OAuth Token File",
                    "has_credentials": path.exists() and path.stat().st_size > 20,
                    "enabled": ("youtube", ch_id) in enabled_keys,
                    "source": path.name,
                }
            )

    # --- 2. Facebook (TokenVault facebook-reels / facebook + schedule.accounts) ---
    fb_seen: set[str] = set()
    for vault_plat in ("facebook-reels", "facebook"):
        for vid in (vault.list_accounts(vault_plat) or []) if vault else []:
            payload = vault.load_account(vault_plat, vid) or {}
            pid = str(payload.get("page_id") or payload.get("account_id") or vid).strip()
            if not pid or pid in fb_seen:
                continue
            fb_seen.add(pid)
            has_tok = bool(payload.get("page_access_token") or payload.get("access_token"))
            out["facebook"].append(
                {
                    "platform": "facebook",
                    "account_id": pid,
                    "display_name": str(payload.get("display_name") or pid),
                    "auth_mode": "Graph API Page Token",
                    "has_credentials": has_tok,
                    "enabled": ("facebook", pid) in enabled_keys,
                    "source": f"vault:{vault_plat}",
                }
            )
    try:
        settings = AutoPublishSettingsStore().load().to_dict()
        for entry in (settings.get("schedule") or {}).get("accounts") or []:
            if not isinstance(entry, dict) or _norm_plat(str(entry.get("platform") or "")) != "facebook":
                continue
            pid = str(entry.get("account_id") or entry.get("public_id") or entry.get("id") or "").strip()
            if not pid or pid in fb_seen:
                continue
            fb_seen.add(pid)
            creds = load_facebook_credentials(pid)
            out["facebook"].append(
                {
                    "platform": "facebook",
                    "account_id": pid,
                    "display_name": str(entry.get("display_name") or pid),
                    "auth_mode": "Graph API Page Token",
                    "has_credentials": bool(creds.get("access_token")),
                    "enabled": ("facebook", pid) in enabled_keys,
                    "source": "schedule_only_missing_token" if not creds.get("access_token") else "vault",
                }
            )
    except Exception:
        pass

    # --- 3. TikTok (TokenVault OAuth + data/newsflow.db tiktok_accounts) ---
    tt_seen: set[str] = set()
    for vid in (vault.list_accounts("tiktok") or []) if vault else []:
        payload = vault.load_account("tiktok", vid) or {}
        uname = str(payload.get("username") or payload.get("open_id") or vid).strip()
        if not uname or uname in tt_seen:
            continue
        tt_seen.add(uname)
        out["tiktok"].append(
            {
                "platform": "tiktok",
                "account_id": uname,
                "display_name": str(payload.get("display_name") or uname),
                "auth_mode": "Content Posting OAuth API",
                "has_credentials": bool(payload.get("access_token") or payload.get("user_access_token")),
                "enabled": ("tiktok", uname) in enabled_keys,
                "source": "vault",
            }
        )
    db_path = _tiktok_db_path()
    if db_path.exists():
        try:
            conn = sqlite3.connect(str(db_path))
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT id, username, display_name, session_data, cookies_path, storage_state_path, proxy, status "
                "FROM tiktok_accounts WHERE COALESCE(status, '') != 'deleted' ORDER BY id"
            ).fetchall()
            conn.close()
            for r in rows:
                uname = str(r["username"] or r["id"]).strip()
                if not uname or uname in tt_seen:
                    continue
                tt_seen.add(uname)
                has_session = bool(r["session_data"] or r["cookies_path"] or r["storage_state_path"])
                out["tiktok"].append(
                    {
                        "platform": "tiktok",
                        "account_id": uname,
                        "display_name": str(r["display_name"] or uname),
                        "auth_mode": "Cookie / Browser Session",
                        "proxy": str(r["proxy"] or ""),
                        "has_credentials": has_session,
                        "enabled": ("tiktok", uname) in enabled_keys,
                        "source": "newsflow.db",
                    }
                )
        except Exception as exc:
            logger.warning("Failed to list tiktok_accounts: %s", exc)

    return out


def verify_account_live(platform: str, account_id: str) -> dict[str, Any]:
    """Perform a live API / session health check for a YouTube, Facebook, or TikTok account."""
    plat = _norm_plat(platform)
    acc = (account_id or "").strip()

    if plat == "youtube":
        pub = YouTubePublisher(account_id=acc)
        if not pub.is_configured():
            return {"ok": False, "platform": "youtube", "account_id": acc, "message": "Chưa tìm thấy file token OAuth cho kênh YouTube này."}
        try:
            creds = pub._load_credentials()
            tok = str(getattr(creds, "token", "") or "").strip()
            if not tok:
                return {"ok": False, "platform": "youtube", "account_id": acc, "message": "Token OAuth không tạo được access_token hợp lệ."}
            resp = httpx.get(
                "https://www.googleapis.com/youtube/v3/channels",
                params={"part": "snippet,statistics", "mine": "true"},
                headers={"Authorization": f"Bearer {tok}"},
                timeout=15.0,
            )
            data = resp.json()
            if resp.status_code >= 400:
                err = (data.get("error") or {}).get("message") or resp.text[:240]
                return {"ok": False, "platform": "youtube", "account_id": acc, "message": f"YouTube API lỗi ({resp.status_code}): {err}"}
            items = data.get("items") or []
            if not items:
                return {"ok": True, "platform": "youtube", "account_id": acc, "message": "OAuth hợp lệ nhưng tài khoản Google chưa có kênh YouTube."}
            ch = items[0]
            title = (ch.get("snippet") or {}).get("title") or acc
            subs = (ch.get("statistics") or {}).get("subscriberCount") or "?"
            return {
                "ok": True,
                "platform": "youtube",
                "account_id": ch.get("id") or acc,
                "display_name": title,
                "message": f"Kết nối sống OK — Kênh: {title} ({subs} sub)",
            }
        except Exception as exc:
            return {"ok": False, "platform": "youtube", "account_id": acc, "message": f"Lỗi xác thực YouTube: {exc}"}

    if plat == "facebook":
        creds = load_facebook_credentials(acc)
        token = creds.get("access_token") or ""
        page_id = creds.get("page_id") or acc
        if not token:
            return {
                "ok": False,
                "platform": "facebook",
                "account_id": acc,
                "message": "Thiếu Page Access Token cho Page này. Dán User Token hoặc Page Token ở mục Kết nối Facebook để nạp tự động.",
            }
        try:
            resp = httpx.get(
                f"{GRAPH_API_BASE}/{page_id}",
                params={"fields": "id,name,fan_count", "access_token": token},
                timeout=15.0,
            )
            data = resp.json()
            if resp.status_code >= 400 or "error" in data:
                err = (data.get("error") or {}).get("message") or resp.text[:240]
                return {"ok": False, "platform": "facebook", "account_id": page_id, "message": f"Facebook Graph lỗi: {err}"}
            name = data.get("name") or page_id
            fans = data.get("fan_count")
            fan_txt = f" ({fans} followers)" if fans is not None else ""
            return {
                "ok": True,
                "platform": "facebook",
                "account_id": str(data.get("id") or page_id),
                "display_name": name,
                "message": f"Kết nối sống OK — Page: {name}{fan_txt}",
            }
        except Exception as exc:
            return {"ok": False, "platform": "facebook", "account_id": page_id, "message": f"Lỗi gọi Graph API: {exc}"}

    if plat == "tiktok":
        creds = load_tiktok_credentials(acc)
        if creds.get("access_token"):
            try:
                resp = httpx.get(
                    "https://open.tiktokapis.com/v2/user/info/",
                    params={"fields": "open_id,display_name"},
                    headers={"Authorization": f"Bearer {creds['access_token']}"},
                    timeout=15.0,
                )
                data = resp.json()
                if resp.status_code < 400 and not (data.get("error") or {}).get("code") in {"access_token_invalid"}:
                    user = (data.get("data") or {}).get("user") or {}
                    return {
                        "ok": True,
                        "platform": "tiktok",
                        "account_id": acc,
                        "display_name": user.get("display_name") or acc,
                        "message": f"OAuth TikTok sống OK ({user.get('display_name') or acc})",
                    }
                return {"ok": False, "platform": "tiktok", "account_id": acc, "message": f"TikTok OAuth lỗi: {str(data)[:220]}"}
            except Exception as exc:
                return {"ok": False, "platform": "tiktok", "account_id": acc, "message": f"Lỗi kiểm tra TikTok OAuth: {exc}"}

        raw_session = creds.get("session_data") or ""
        cookies_path = creds.get("cookies_path") or ""
        if raw_session:
            has_sid = any(k in raw_session for k in ("sessionid", "sid_tt", "sessionid_ss"))
            return {
                "ok": has_sid,
                "platform": "tiktok",
                "account_id": acc,
                "message": "Session Cookie hợp lệ (có sessionid/sid_tt, sẵn sàng đăng qua Playwright)."
                if has_sid
                else "Session thiếu cookie sessionid/sid_tt — cần cập nhật cookie mới.",
            }
        if cookies_path and Path(cookies_path).exists():
            return {"ok": True, "platform": "tiktok", "account_id": acc, "message": f"Tìm thấy file cookie: {cookies_path}"}
        return {"ok": False, "platform": "tiktok", "account_id": acc, "message": "Chưa có OAuth token hoặc session cookie cho tài khoản TikTok này."}

    return {"ok": False, "platform": plat, "account_id": acc, "message": "Nền tảng không hỗ trợ."}


def connect_facebook_pages(
    *,
    access_token: str,
    page_id: str = "",
    display_name: str = "",
    auto_enable: bool = True,
) -> dict[str, Any]:
    """Connect 1 Facebook Page (via Page Token) OR sync ALL managed Pages (via User Token)."""
    tok = (access_token or "").strip()
    if not tok:
        raise ValueError("Thiếu Facebook Access Token.")

    vault = _get_vault()
    if vault is None:
        raise RuntimeError("TokenVault không khả dụng.")
    saved_pages: list[dict[str, Any]] = []
    now_iso = datetime.now(timezone.utc).isoformat()

    if page_id.strip():
        pid = page_id.strip()
        resp = httpx.get(
            f"{GRAPH_API_BASE}/{pid}",
            params={"fields": "id,name", "access_token": tok},
            timeout=15.0,
        )
        data = resp.json()
        if resp.status_code >= 400 or "error" in data:
            raise RuntimeError((data.get("error") or {}).get("message") or f"Graph API error {resp.status_code}")
        resolved_id = str(data.get("id") or pid)
        resolved_name = str(display_name.strip() or data.get("name") or resolved_id)
        vault.save_account(
            "facebook-reels",
            resolved_id,
            {
                "page_id": resolved_id,
                "account_id": resolved_id,
                "display_name": resolved_name,
                "page_access_token": tok,
                "access_token": tok,
                "status": "connected",
                "updated_at": now_iso,
            },
        )
        if auto_enable:
            toggle_account_autopublish("facebook", resolved_id, resolved_name, True)
        saved_pages.append({"page_id": resolved_id, "display_name": resolved_name})
    else:
        # Auto-discover every Facebook Page managed by this User Access Token!
        resp = httpx.get(
            f"{GRAPH_API_BASE}/me/accounts",
            params={"fields": "id,name,access_token", "limit": "50", "access_token": tok},
            timeout=20.0,
        )
        data = resp.json()
        if resp.status_code >= 400 or "error" in data:
            raise RuntimeError((data.get("error") or {}).get("message") or f"Graph API error {resp.status_code}")
        pages = data.get("data") or []
        if not pages:
            raise RuntimeError("Token hợp lệ nhưng không trả về Page nào. Hãy cấp quyền pages_show_list & pages_manage_posts hoặc nhập trực tiếp Page ID.")
        for page in pages:
            pid = str(page.get("id") or "").strip()
            pname = str(page.get("name") or pid).strip()
            ptok = str(page.get("access_token") or tok).strip()
            if not pid or not ptok:
                continue
            vault.save_account(
                "facebook-reels",
                pid,
                {
                    "page_id": pid,
                    "account_id": pid,
                    "display_name": pname,
                    "page_access_token": ptok,
                    "access_token": ptok,
                    "status": "connected",
                    "updated_at": now_iso,
                },
            )
            if auto_enable:
                toggle_account_autopublish("facebook", pid, pname, True)
            saved_pages.append({"page_id": pid, "display_name": pname})

    return {"ok": True, "count": len(saved_pages), "pages": saved_pages}


def connect_youtube_token(
    *,
    token_json: str,
    channel_id: str = "",
    display_name: str = "",
    auto_enable: bool = True,
) -> dict[str, Any]:
    """Import & verify a Google OAuth token JSON for YouTube Data API v3."""
    raw = (token_json or "").strip()
    if not raw:
        raise ValueError("Thiếu nội dung JSON OAuth token của YouTube.")
    parsed = json.loads(raw)
    if not isinstance(parsed, dict) or not (parsed.get("refresh_token") or parsed.get("token")):
        raise ValueError("JSON không hợp lệ — cần chứa refresh_token hoặc token từ Google OAuth.")

    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    creds = Credentials.from_authorized_user_info(parsed)
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
    access_tok = str(creds.token or "").strip()

    resolved_id = channel_id.strip()
    resolved_name = display_name.strip()
    if access_tok:
        resp = httpx.get(
            "https://www.googleapis.com/youtube/v3/channels",
            params={"part": "snippet", "mine": "true"},
            headers={"Authorization": f"Bearer {access_tok}"},
            timeout=15.0,
        )
        if resp.status_code < 400:
            items = resp.json().get("items") or []
            if items:
                resolved_id = resolved_id or str(items[0].get("id") or "")
                resolved_name = resolved_name or str((items[0].get("snippet") or {}).get("title") or "")

    resolved_id = resolved_id or f"yt_{int(datetime.now().timestamp())}"
    resolved_name = resolved_name or resolved_id

    tokens_dir = ROOT_DIR / "tokens"
    tokens_dir.mkdir(parents=True, exist_ok=True)
    token_path = tokens_dir / f"youtube_{resolved_id}.json"
    token_path.write_text(creds.to_json(), encoding="utf-8")

    vault = _get_vault()
    if vault is None:
        raise RuntimeError("TokenVault không khả dụng.")
    vault.save_account(
        "youtube",
        resolved_id,
        {
            "channel_id": resolved_id,
            "account_id": resolved_id,
            "display_name": resolved_name,
            "oauth_tokens_path": str(token_path),
            "status": "connected",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    if auto_enable:
        toggle_account_autopublish("youtube", resolved_id, resolved_name, True)
    return {
        "ok": True,
        "channel_id": resolved_id,
        "display_name": resolved_name,
        "token_path": str(token_path),
    }


def connect_tiktok_account(
    *,
    username: str,
    mode: str = "cookie",
    access_token: str = "",
    session_json: str = "",
    proxy: str = "",
    auto_enable: bool = True,
) -> dict[str, Any]:
    """Connect a TikTok account via Content Posting OAuth token OR Cookie/Session JSON."""
    uname = (username or "").strip().lstrip("@")
    if not uname:
        raise ValueError("Thiếu username TikTok.")

    now_iso = datetime.now(timezone.utc).isoformat()
    if mode == "oauth":
        tok = (access_token or "").strip()
        if not tok:
            raise ValueError("Thiếu TikTok OAuth Access Token.")
        vault = _get_vault()
        if vault is None:
            raise RuntimeError("TokenVault không khả dụng.")
        vault.save_account(
            "tiktok",
            uname,
            {
                "username": uname,
                "display_name": uname,
                "access_token": tok,
                "user_access_token": tok,
                "status": "connected",
                "updated_at": now_iso,
            },
        )
    else:
        raw = (session_json or "").strip()
        if not raw:
            raise ValueError("Thiếu Cookie JSON hoặc giá trị sessionid của TikTok.")
        # Accept either full cookie JSON or bare sessionid string
        if not raw.startswith(("{", "[")):
            raw = json.dumps({"cookies": [{"name": "sessionid", "value": raw, "domain": ".tiktok.com", "path": "/"}]})
        db_path = _tiktok_db_path()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tiktok_accounts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT UNIQUE,
                    display_name TEXT,
                    cookies_path TEXT,
                    session_data TEXT,
                    storage_state_path TEXT,
                    proxy TEXT,
                    status TEXT DEFAULT 'active',
                    created_at TEXT,
                    updated_at TEXT,
                    is_enabled INTEGER DEFAULT 1
                )
                """
            )
            row = conn.execute("SELECT id FROM tiktok_accounts WHERE username = ?", (uname,)).fetchone()
            if row:
                conn.execute(
                    "UPDATE tiktok_accounts SET session_data=?, proxy=?, status='active', updated_at=?, is_enabled=1 WHERE username=?",
                    (raw, proxy.strip(), now_iso, uname),
                )
            else:
                conn.execute(
                    "INSERT INTO tiktok_accounts (username, display_name, session_data, proxy, status, created_at, updated_at, is_enabled) "
                    "VALUES (?, ?, ?, ?, 'active', ?, ?, 1)",
                    (uname, uname, raw, proxy.strip(), now_iso, now_iso),
                )
            conn.commit()
        finally:
            conn.close()

    if auto_enable:
        toggle_account_autopublish("tiktok", uname, uname, True)
    return {"ok": True, "username": uname, "mode": mode}


def toggle_account_autopublish(platform: str, account_id: str, display_name: str, enabled: bool) -> dict[str, Any]:
    """Enable or disable a social account inside AutoPublishSettingsStore (schedule.accounts)."""
    plat = _norm_plat(platform)
    stored_plat = "facebook-reels" if plat == "facebook" else plat
    acc_id = (account_id or "").strip()
    if not plat or not acc_id:
        raise ValueError("Thiếu platform hoặc account_id.")

    store = AutoPublishSettingsStore()
    data = store.load().to_dict()
    schedule = dict(data.get("schedule") or {})
    accounts = [a for a in (schedule.get("accounts") or []) if isinstance(a, dict)]

    # Remove existing entry for (plat, acc_id)
    filtered = [
        a
        for a in accounts
        if not (
            _norm_plat(str(a.get("platform") or "")) == plat
            and str(a.get("account_id") or a.get("public_id") or a.get("id") or "").strip() == acc_id
        )
    ]
    if enabled:
        filtered.append(
            {
                "id": f"{stored_plat}:{acc_id}",
                "platform": stored_plat,
                "account_id": acc_id,
                "public_id": acc_id,
                "display_name": (display_name or acc_id).strip(),
                "group": "",
            }
        )
    schedule["accounts"] = filtered
    data["schedule"] = schedule
    store.save(AutoPublishSettings.from_dict(data))
    return {"ok": True, "platform": plat, "account_id": acc_id, "enabled": enabled, "total_enabled": len(filtered)}


def publish_video_to_accounts(
    *,
    video_path: Path,
    title: str,
    caption: str,
    hashtags: list[str],
    targets: list[dict[str, str]],
    dry_run: bool = False,
) -> list[dict[str, Any]]:
    """Upload a rendered MP4 to 1 or multiple YouTube / Facebook / TikTok accounts."""
    if not video_path.exists():
        raise FileNotFoundError(f"Không tìm thấy file video: {video_path}")
    results: list[dict[str, Any]] = []
    for target in targets:
        plat = _norm_plat(str(target.get("platform") or ""))
        acc_id = str(target.get("account_id") or "").strip()
        if not plat or not acc_id:
            continue
        if dry_run:
            results.append(
                {
                    "platform": plat,
                    "account_id": acc_id,
                    "success": True,
                    "message": f"[Dry-Run] Đã giả lập đăng {video_path.name} lên {plat}:{acc_id}",
                    "url": None,
                }
            )
            continue
        try:
            if plat == "youtube":
                pub = YouTubePublisher(account_id=acc_id)
                res = pub.publish(video_path, caption=caption or title, hashtags=hashtags, title=title)
            elif plat == "facebook":
                pub = FacebookPublisher(account_id=acc_id)
                res = pub.publish(video_path, caption=caption or title, hashtags=hashtags, title=title)
            elif plat == "tiktok":
                pub = TikTokPublisher(account_id=acc_id)
                res = pub.publish(video_path, caption=caption or title, hashtags=hashtags, title=title)
            else:
                results.append({"platform": plat, "account_id": acc_id, "success": False, "message": "Unsupported platform"})
                continue
            results.append(
                {
                    "platform": plat,
                    "account_id": acc_id,
                    "success": bool(res.success),
                    "message": res.message,
                    "url": res.url,
                    "post_id": res.post_id,
                    "error": res.error,
                }
            )
        except Exception as exc:
            logger.exception("Publish failed (%s:%s)", plat, acc_id)
            results.append(
                {
                    "platform": plat,
                    "account_id": acc_id,
                    "success": False,
                    "message": str(exc),
                    "error": str(exc),
                }
            )
    return results


def verify_all_accounts() -> dict[str, list[dict[str, Any]]]:
    """Verify every discovered YouTube, Facebook, and TikTok account concurrently."""
    from concurrent.futures import ThreadPoolExecutor

    all_accs = list_all_social_accounts()
    tasks: list[tuple[str, str]] = []
    for plat in ("youtube", "facebook", "tiktok"):
        for a in all_accs.get(plat, []):
            tasks.append((plat, a["account_id"]))

    results: dict[str, list[dict[str, Any]]] = {"youtube": [], "facebook": [], "tiktok": []}
    if not tasks:
        return results
    with ThreadPoolExecutor(max_workers=min(8, len(tasks))) as pool:
        futs = [(plat, pool.submit(verify_account_live, plat, aid)) for plat, aid in tasks]
        for plat, fut in futs:
            try:
                results[plat].append(fut.result())
            except Exception as exc:
                results[plat].append({"ok": False, "platform": plat, "message": str(exc)})
    return results


def start_oauth_browser_login(
    *,
    platform: str,
    app_id: str = "",
    app_secret: str = "",
    auto_enable: bool = True,
) -> dict[str, Any]:
    """Trigger 1-click OAuth browser login (Google/YouTube or Facebook App) via AccountManager."""
    from app.core.accounts.account_manager import AccountManager

    plat = _norm_plat(platform)
    mgr = AccountManager()
    if plat == "youtube":
        if app_id.strip() and app_secret.strip():
            mgr.save_credentials("youtube", {"client_id": app_id.strip(), "client_secret": app_secret.strip()})
        creds_cfg = mgr.load_credentials("youtube") or {}
        accounts = mgr.start_login("youtube")
        connected: list[dict[str, Any]] = []
        tokens_dir = ROOT_DIR / "tokens"
        tokens_dir.mkdir(parents=True, exist_ok=True)
        for acc in accounts:
            ch_id = str(acc.channel_id or acc.account_id or acc.id).strip()
            access_tok = mgr.token_store.decrypt(acc.access_token_encrypted)
            refresh_tok = mgr.token_store.decrypt(acc.refresh_token_encrypted)
            token_path = tokens_dir / f"youtube_{ch_id}.json"
            token_payload = {
                "token": access_tok,
                "refresh_token": refresh_tok,
                "token_uri": "https://oauth2.googleapis.com/token",
                "client_id": str(creds_cfg.get("client_id") or ""),
                "client_secret": str(creds_cfg.get("client_secret") or ""),
                "scopes": list(acc.scopes or []),
            }
            token_path.write_text(json.dumps(token_payload, ensure_ascii=False, indent=2), encoding="utf-8")
            vault = _get_vault()
            if vault is not None:
                vault.save_account(
                    "youtube",
                    ch_id,
                    {
                        "channel_id": ch_id,
                        "account_id": ch_id,
                        "display_name": acc.display_name or ch_id,
                        "oauth_tokens_path": str(token_path),
                        "status": "connected",
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                    },
                )
            if auto_enable:
                toggle_account_autopublish("youtube", ch_id, acc.display_name or ch_id, True)
            connected.append({"account_id": ch_id, "display_name": acc.display_name or ch_id})
        return {"ok": True, "platform": "youtube", "count": len(connected), "accounts": connected}

    if plat == "facebook":
        if app_id.strip() and app_secret.strip():
            mgr.save_credentials("facebook-reels", {"app_id": app_id.strip(), "app_secret": app_secret.strip()})
        accounts = mgr.start_login("facebook-reels")
        connected = []
        vault = _get_vault()
        now_iso = datetime.now(timezone.utc).isoformat()
        for acc in accounts:
            pid = str(acc.page_id or acc.account_id or acc.id).strip()
            ptok = mgr.token_store.decrypt(acc.access_token_encrypted)
            if vault is not None and pid and ptok:
                vault.save_account(
                    "facebook-reels",
                    pid,
                    {
                        "page_id": pid,
                        "account_id": pid,
                        "display_name": acc.display_name or pid,
                        "page_access_token": ptok,
                        "access_token": ptok,
                        "status": "connected",
                        "updated_at": now_iso,
                    },
                )
            if auto_enable and pid:
                toggle_account_autopublish("facebook", pid, acc.display_name or pid, True)
            connected.append({"account_id": pid, "display_name": acc.display_name or pid})
        return {"ok": True, "platform": "facebook", "count": len(connected), "accounts": connected}

    raise ValueError("Chỉ hỗ trợ OAuth 1-click cho YouTube và Facebook.")

