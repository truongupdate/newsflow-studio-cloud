from __future__ import annotations

import logging
import time
import urllib.parse
import webbrowser
from typing import Any

import requests

from app.core.accounts.account_manager import SocialAccountProvider
from app.core.accounts.models import SocialAccount, SocialAccountStatus, account_db_id
from app.core.accounts.oauth_server import create_local_oauth_server
from app.core.http_retry import is_retryable_http_status, response_retry_reason, run_with_retry

logger = logging.getLogger(__name__)
TIKTOK_SCOPES = ("user.info.basic", "video.publish")
TIKTOK_POST_SCOPES = {"video.publish", "video.upload"}


class TikTokAccountProvider(SocialAccountProvider):
    platform = "tiktok"
    required_scopes = TIKTOK_SCOPES

    def start_login(self, *, account_label: str = "") -> list[SocialAccount]:
        credentials = self.token_store.load_credentials(self.platform)
        client_key = credentials.get("client_key", "").strip()
        client_secret = credentials.get("client_secret", "").strip()
        if not client_key or not client_secret:
            raise ValueError("TikTok cần TIKTOK_CLIENT_KEY/TIKTOK_CLIENT_SECRET hoặc cấu hình OAuth trong popup.")
        server = create_local_oauth_server(path="/callback")
        try:
            params = {
                "client_key": client_key,
                "redirect_uri": server.redirect_uri,
                "response_type": "code",
                "scope": ",".join(TIKTOK_SCOPES),
                "state": server.state,
            }
            webbrowser.open("https://www.tiktok.com/v2/auth/authorize/?" + urllib.parse.urlencode(params))
            callback = server.wait_for_callback()
        finally:
            server.close()
        if callback.error:
            raise RuntimeError(f"TikTok OAuth lỗi: {callback.error}")
        if not callback.code:
            raise RuntimeError("Không nhận được OAuth code từ TikTok.")
        return self.handle_oauth_callback(callback.code, server.redirect_uri, account_label=account_label)

    def handle_oauth_callback(self, code: str, redirect_uri: str, *, account_label: str = "") -> list[SocialAccount]:
        credentials = self.token_store.load_credentials(self.platform)
        client_key = credentials.get("client_key", "").strip()
        client_secret = credentials.get("client_secret", "").strip()
        token_data = _post_form(
            "https://open.tiktokapis.com/v2/oauth/token/",
            data={
                "client_key": client_key,
                "client_secret": client_secret,
                "code": code,
                "grant_type": "authorization_code",
                "redirect_uri": redirect_uri,
            },
            timeout=self.timeout,
            context="TikTok OAuth token",
        )
        access_token = str(token_data.get("access_token") or "")
        refresh_token = str(token_data.get("refresh_token") or "")
        open_id = str(token_data.get("open_id") or "")
        scopes = _normalize_scope_list(token_data.get("scope"))
        expires_at = time.time() + int(token_data.get("expires_in") or 86400)
        info = self._user_info(access_token)
        open_id = str(info.get("open_id") or open_id)
        missing = self._missing_required_scopes(scopes)
        can_post, check_message = self._creator_posting_status(access_token, scopes)
        status = (
            SocialAccountStatus.CONNECTED.value
            if not missing and can_post
            else SocialAccountStatus.MISSING_PERMISSION.value
        )
        if not open_id:
            raise RuntimeError("TikTok không trả open_id cho tài khoản vừa đăng nhập.")
        account = SocialAccount(
            id=account_db_id(self.platform, open_id),
            platform=self.platform,
            display_name=str(info.get("display_name") or account_label or open_id),
            account_id=open_id,
            open_id=open_id,
            avatar_url=str(info.get("avatar_url") or ""),
            token_expires_at=expires_at,
            scopes=scopes,
            status=status,
            last_checked_at=time.time(),
            metadata={
                "can_post": bool(not missing and can_post),
                "missing_scopes": missing,
                "posting_check": check_message,
                "mode": "content_posting_api",
            },
        )
        stored = self._upsert_account(
            account,
            access_token=access_token,
            refresh_token=refresh_token,
            legacy_payload={
                "mode": "content_posting_api",
                "open_id": open_id,
                "client_key": client_key,
                "client_secret": client_secret,
            },
        )
        return [stored]

    def refresh_token(self, account_id: str) -> SocialAccount:
        account = self._load_account(account_id)
        credentials = self.token_store.load_credentials(self.platform)
        client_key = credentials.get("client_key", "").strip()
        client_secret = credentials.get("client_secret", "").strip()
        _access_token, refresh_token = self._decrypted_tokens(account)
        if not refresh_token or not client_key or not client_secret:
            message = "TikTok token hết hạn và thiếu refresh_token/client secret để làm mới."
            self._mark_token_expired(account, message)
            raise RuntimeError(message)
        data = _post_form(
            "https://open.tiktokapis.com/v2/oauth/token/",
            data={
                "client_key": client_key,
                "client_secret": client_secret,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            },
            timeout=self.timeout,
            context="TikTok refresh token",
        )
        access_token = str(data.get("access_token") or "")
        new_refresh = str(data.get("refresh_token") or refresh_token)
        account.token_expires_at = time.time() + int(data.get("expires_in") or 86400)
        if data.get("scope"):
            account.scopes = _normalize_scope_list(data.get("scope"))
        missing = self._missing_required_scopes(account.scopes)
        account.status = (
            SocialAccountStatus.MISSING_PERMISSION.value if missing else SocialAccountStatus.CONNECTED.value
        )
        account.last_checked_at = time.time()
        account.metadata.update(
            {
                "can_post": not missing,
                "missing_scopes": missing,
                "last_error": "" if not missing else "Token TikTok thiếu quyền cần thiết.",
            }
        )
        return self._upsert_account(
            account,
            access_token=access_token,
            refresh_token=new_refresh,
            legacy_payload={
                "mode": "content_posting_api",
                "open_id": account.open_id,
                "client_key": client_key,
                "client_secret": client_secret,
            },
        )

    def check_account(self, account_id: str) -> dict[str, Any]:
        account = self._ensure_valid_token(account_id)
        access_token, refresh_token = self._decrypted_tokens(account)
        info = self._user_info(access_token)
        scopes = account.scopes
        missing = self._missing_required_scopes(scopes)
        can_post, check_message = self._creator_posting_status(access_token, scopes)
        open_id = str(info.get("open_id") or "")
        known_open_id = str(account.open_id or account.account_id or "")
        if not open_id:
            message = "Không đọc được open_id TikTok. Hãy kiểm tra scope user.info.basic hoặc đăng nhập lại."
            stored = self._mark_api_error(account, message)
            return {
                "ok": False,
                "status": stored.status,
                "display_name": stored.display_name,
                "open_id": stored.open_id,
                "scopes": stored.scopes,
                "missing_scopes": missing,
                "message": message,
            }
        if known_open_id and known_open_id != open_id:
            message = f"Token TikTok đang trỏ tới open_id {open_id}, không khớp tài khoản đã lưu {known_open_id}."
            stored = self._mark_api_error(account, message)
            return {
                "ok": False,
                "status": stored.status,
                "display_name": stored.display_name,
                "open_id": stored.open_id,
                "scopes": stored.scopes,
                "missing_scopes": missing,
                "message": message,
            }
        status = (
            SocialAccountStatus.CONNECTED.value
            if not missing and can_post
            else SocialAccountStatus.MISSING_PERMISSION.value
        )
        account.display_name = str(info.get("display_name") or account.display_name)
        account.open_id = open_id
        account.account_id = account.open_id or account.account_id
        account.avatar_url = str(info.get("avatar_url") or account.avatar_url)
        account.status = status
        account.last_checked_at = time.time()
        account.metadata.update(
            {
                "can_post": bool(not missing and can_post),
                "missing_scopes": missing,
                "posting_check": check_message,
                "mode": "content_posting_api",
                "last_error": "" if not missing and can_post else check_message or "Thiếu quyền đăng video TikTok.",
            }
        )
        stored = self._upsert_account(
            account,
            access_token=access_token,
            refresh_token=refresh_token,
            legacy_payload={
                "mode": "content_posting_api",
                "open_id": account.open_id,
                **self.token_store.load_credentials(self.platform),
            },
        )
        return {
            "ok": not missing and can_post,
            "status": stored.status,
            "display_name": stored.display_name,
            "open_id": stored.open_id,
            "scopes": stored.scopes,
            "missing_scopes": missing,
            "message": "OK có thể đăng"
            if not missing and can_post
            else check_message or "Thiếu quyền đăng video TikTok.",
        }

    def get_account_info(self, account_id: str) -> dict[str, Any]:
        return self.check_account(account_id)

    def _ensure_valid_token(self, account_id: str) -> SocialAccount:
        account = self._load_account(account_id)
        if account.token_expires_at and account.token_expires_at <= time.time() + 60:
            return self.refresh_token(account_id)
        return account

    def _missing_required_scopes(self, scopes: list[str]) -> list[str]:
        granted = {str(scope).strip() for scope in scopes if str(scope).strip()}
        missing: list[str] = []
        if "user.info.basic" not in granted:
            missing.append("user.info.basic")
        if not TIKTOK_POST_SCOPES.intersection(granted):
            missing.append("video.publish hoặc video.upload")
        return missing

    def _user_info(self, access_token: str) -> dict[str, Any]:
        response = _request_with_retry(
            "GET",
            "https://open.tiktokapis.com/v2/user/info/",
            headers={"Authorization": f"Bearer {access_token}"},
            params={"fields": "open_id,union_id,avatar_url,display_name"},
            timeout=self.timeout,
            context="TikTok user.info",
        )
        data = _json_or_error(response, "TikTok user.info")
        error = data.get("error") or {}
        if isinstance(error, dict) and str(error.get("code") or "").lower() not in {"", "ok"}:
            raise RuntimeError(f"TikTok user.info lỗi: {error.get('message') or error}")
        user = (data.get("data") or {}).get("user") or data.get("data") or {}
        return user if isinstance(user, dict) else {}

    def _creator_posting_status(self, access_token: str, scopes: list[str]) -> tuple[bool, str]:
        if not TIKTOK_POST_SCOPES.intersection(scopes):
            return False, "Token thiếu scope video.publish hoặc video.upload."
        try:
            response = _request_with_retry(
                "POST",
                "https://open.tiktokapis.com/v2/post/publish/creator_info/query/",
                headers={"Authorization": f"Bearer {access_token}", "Content-Type": "application/json; charset=UTF-8"},
                json={},
                timeout=self.timeout,
                context="TikTok creator_info/query",
            )
            data = _json_or_error(response, "TikTok creator_info/query")
        except Exception as exc:
            message = str(exc)
            if "access" in message.lower() or "scope" in message.lower() or "permission" in message.lower():
                return False, "App TikTok/token chưa có quyền Content Posting API hoặc chưa được duyệt."
            return False, message
        error = data.get("error") or {}
        if isinstance(error, dict) and str(error.get("code") or "").lower() not in {"", "ok"}:
            return False, str(error.get("message") or error)
        return True, "OK có thể đăng"


def _post_form(url: str, *, data: dict[str, Any], timeout: int, context: str) -> dict[str, Any]:
    response = _request_with_retry("POST", url, data=data, timeout=timeout, context=context)
    return _json_or_error(response, context)


def _request_with_retry(method: str, url: str, *, timeout: int, context: str, **kwargs: Any) -> requests.Response:
    try:
        return run_with_retry(
            lambda: requests.request(method, url, timeout=timeout, **kwargs),
            attempts=3,
            context=context,
            should_retry_result=lambda item: is_retryable_http_status(getattr(item, "status_code", 0)),
            result_reason=response_retry_reason,
            on_retry=lambda message: logger.info(message),
        )
    except requests.RequestException as exc:
        raise RuntimeError(f"{context} loi mang sau khi retry: {exc}") from exc


def _json_or_error(response: requests.Response, context: str) -> dict[str, Any]:
    if response.status_code >= 400:
        raise RuntimeError(f"{context} lỗi HTTP {response.status_code}: {response.text[:600]}")
    if not response.content:
        return {}
    try:
        payload = response.json()
    except ValueError as exc:
        raise RuntimeError(f"{context} không trả JSON hợp lệ.") from exc
    if isinstance(payload, dict) and payload.get("error"):
        error = payload.get("error")
        if isinstance(error, dict) and str(error.get("code") or "").lower() not in {"", "ok"}:
            raise RuntimeError(f"{context} lỗi: {error.get('message') or error}")
    return payload if isinstance(payload, dict) else {}


def _normalize_scope_list(value: object) -> list[str]:
    if isinstance(value, str):
        return [part.strip() for part in value.replace(",", " ").split() if part.strip()]
    if isinstance(value, list):
        return [str(part).strip() for part in value if str(part).strip()]
    return []
