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
YOUTUBE_SCOPES = (
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",

    "https://www.googleapis.com/auth/youtube.force-ssl",
)


class YouTubeAccountProvider(SocialAccountProvider):
    platform = "youtube"
    required_scopes = YOUTUBE_SCOPES

    def start_login(self, *, account_label: str = "") -> list[SocialAccount]:
        credentials = self.token_store.load_credentials(self.platform)
        client_id = credentials.get("client_id", "").strip()
        client_secret = credentials.get("client_secret", "").strip()
        if not client_id or not client_secret:
            raise ValueError(
                "YouTube cần YOUTUBE_CLIENT_ID/YOUTUBE_CLIENT_SECRET hoặc cấu hình OAuth trong popup.\n"
                "Vui lòng thiết lập thông tin xác thực trong phần Cài đặt."
            )


        server = create_local_oauth_server(path="/callback")
        try:
            params = {
                "client_id": client_id,
                "redirect_uri": server.redirect_uri,
                "response_type": "code",
                "scope": " ".join(YOUTUBE_SCOPES),
                "access_type": "offline",
                "prompt": "consent",
                "include_granted_scopes": "true",
                "state": server.state,
            }
            webbrowser.open("https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(params))
            callback = server.wait_for_callback()
        finally:
            server.close()
        if callback.error:
            raise RuntimeError(f"YouTube OAuth lỗi: {callback.error}")
        if not callback.code:
            raise RuntimeError("Không nhận được mã xác thực OAuth từ YouTube.")
        return self.handle_oauth_callback(callback.code, server.redirect_uri, account_label=account_label)

    def handle_oauth_callback(self, code: str, redirect_uri: str, *, account_label: str = "") -> list[SocialAccount]:
        credentials = self.token_store.load_credentials(self.platform)
        client_id = credentials.get("client_id", "").strip()
        client_secret = credentials.get("client_secret", "").strip()
        token_data = _post_json(
            "https://oauth2.googleapis.com/token",
            data={
                "code": code,
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
            timeout=self.timeout,
            context="YouTube OAuth token",
        )
        access_token = str(token_data.get("access_token") or "")
        refresh_token = str(token_data.get("refresh_token") or "")
        expires_at = time.time() + int(token_data.get("expires_in") or 3600)
        scopes = _normalize_scope_list(token_data.get("scope")) or self._token_scopes(access_token)
        info = self._channel_info(access_token)
        channel_id = str(info.get("channel_id") or "")
        if not channel_id:
            raise RuntimeError("YouTube không trả về channel_id cho tài khoản vừa đăng nhập.")
        missing = [scope for scope in YOUTUBE_SCOPES if scope not in scopes]
        status = SocialAccountStatus.MISSING_PERMISSION.value if missing else SocialAccountStatus.CONNECTED.value
        account = SocialAccount(
            id=account_db_id(self.platform, channel_id),
            platform=self.platform,
            display_name=str(info.get("display_name") or account_label or channel_id),
            account_id=channel_id,
            channel_id=channel_id,
            avatar_url=str(info.get("avatar_url") or ""),
            token_expires_at=expires_at,
            scopes=scopes,
            status=status,
            last_checked_at=time.time(),
            metadata={
                "can_post": not missing,
                "missing_scopes": missing,
                "client_id": client_id,
            },
        )
        stored = self._upsert_account(
            account,
            access_token=access_token,
            refresh_token=refresh_token,
            legacy_payload={
                "client_id": client_id,
                "client_secret": client_secret,
                "display_name": str(info.get("display_name") or channel_id),
                "channel_id": channel_id,
                "avatar_url": str(info.get("avatar_url") or ""),
            },
        )
        return [stored]

    def refresh_token(self, account_id: str) -> SocialAccount:
        account = self._load_account(account_id)
        credentials = self.token_store.load_credentials(self.platform)
        client_id = str(account.metadata.get("client_id") or credentials.get("client_id") or "")
        client_secret = str(credentials.get("client_secret") or "")
        _access, refresh_token = self._decrypted_tokens(account)
        if not refresh_token or not client_id or not client_secret:
            message = "YouTube token hết hạn và thiếu refresh_token/client OAuth để làm mới.\nVui lòng đăng nhập lại."
            self._mark_token_expired(account, message)
            raise RuntimeError(message)
        data = _post_json(
            "https://oauth2.googleapis.com/token",
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
            timeout=self.timeout,
            context="YouTube refresh token",
        )
        access_token = str(data.get("access_token") or "")
        account.token_expires_at = time.time() + int(data.get("expires_in") or 3600)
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
                "last_error": "" if not missing else "Token YouTube thiếu quyền cần thiết.",
            }
        )
        return self._upsert_account(
            account,
            access_token=access_token,
            refresh_token=refresh_token,
            legacy_payload={"client_id": client_id, "client_secret": client_secret},
        )

    def check_account(self, account_id: str) -> dict[str, Any]:
        account = self._ensure_valid_token(account_id)
        access_token, _refresh_token = self._decrypted_tokens(account)
        scopes = self._token_scopes(access_token) or account.scopes
        info = self._channel_info(access_token)
        missing = self._missing_required_scopes(scopes)
        channel_id = str(info.get("channel_id") or "")
        known_channel_id = str(account.channel_id or account.account_id or "")
        if not channel_id:
            message = "Không thể lấy thông tin kênh YouTube. Vui lòng kiểm tra quyền truy cập."
            stored = self._mark_api_error(account, message)
            return {
                "ok": False,
                "status": stored.status,
                "display_name": stored.display_name,
                "channel_id": stored.channel_id,
                "scopes": stored.scopes,
                "missing_scopes": missing,
                "message": message,
            }
        if known_channel_id and known_channel_id != channel_id:
            message = (
                f"Token YouTube đang trỏ tới channel {channel_id}, không khớp tài khoản đã lưu {known_channel_id}."
            )
            stored = self._mark_api_error(account, message)
            return {
                "ok": False,
                "status": stored.status,
                "display_name": stored.display_name,
                "channel_id": stored.channel_id,
                "scopes": stored.scopes,
                "missing_scopes": missing,
                "message": message,
            }
        status = SocialAccountStatus.MISSING_PERMISSION.value if missing else SocialAccountStatus.CONNECTED.value
        account.display_name = str(info.get("display_name") or account.display_name)
        account.channel_id = channel_id
        account.account_id = account.channel_id or account.account_id
        account.avatar_url = str(info.get("avatar_url") or account.avatar_url)
        account.scopes = scopes
        account.status = status
        account.last_checked_at = time.time()
        account.metadata.update(
            {
                "can_post": not missing,
                "missing_scopes": missing,
                "last_error": "" if not missing else "Tài khoản YouTube thiếu scope upload/readonly/comment.",
            }
        )
        credentials = self.token_store.load_credentials(self.platform)
        stored = self._upsert_account(
            account,
            access_token=access_token,
            refresh_token=self._decrypted_tokens(account)[1],
            legacy_payload={
                "client_id": str(account.metadata.get("client_id") or credentials.get("client_id") or ""),
                "client_secret": str(credentials.get("client_secret") or ""),
            },
        )
        return {
            "ok": not missing,
            "status": stored.status,
            "display_name": stored.display_name,
            "channel_id": stored.channel_id,
            "scopes": stored.scopes,
            "missing_scopes": missing,
            "message": "OK có thể đăng" if not missing else "Tài khoản thiếu quyền youtube.upload/youtube.readonly/youtube.force-ssl.",
        }

    def get_account_info(self, account_id: str) -> dict[str, Any]:
        return self.check_account(account_id)

    def revoke_account(self, account_id: str) -> None:
        row = self.database.get_social_account(account_id)
        if row:
            account = SocialAccount.from_row(row)
            access_token, refresh_token = self._decrypted_tokens(account)
            token = access_token or refresh_token
            if token:
                try:
                    _request_with_retry(
                        "POST",
                        "https://oauth2.googleapis.com/revoke",
                        params={"token": token},
                        timeout=15,
                        context="YouTube revoke token",
                    )
                except Exception:
                    logger.warning("YouTube token revoke request failed; continuing with local removal.", exc_info=True)
        super().revoke_account(account_id)

    def _ensure_valid_token(self, account_id: str) -> SocialAccount:
        account = self._load_account(account_id)
        if account.token_expires_at and account.token_expires_at <= time.time() + 60:
            return self.refresh_token(account_id)
        return account

    def _channel_info(self, access_token: str) -> dict[str, Any]:
        response = _request_with_retry(
            "GET",
            "https://www.googleapis.com/youtube/v3/channels",
            params={"part": "id,snippet", "mine": "true"},
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=self.timeout,
            context="YouTube channels.list",
        )
        data = _json_or_error(response, "YouTube channels.list")
        item = (data.get("items") or [{}])[0]
        snippet = item.get("snippet") or {}
        thumbnails = snippet.get("thumbnails") or {}
        avatar = ""
        if isinstance(thumbnails, dict):
            avatar = str((thumbnails.get("default") or thumbnails.get("medium") or {}).get("url") or "")
        return {
            "channel_id": item.get("id") or "",
            "display_name": snippet.get("title") or item.get("id") or "",
            "avatar_url": avatar,
            "raw": item,
        }

    def _token_scopes(self, access_token: str) -> list[str]:
        if not access_token:
            return []
        try:
            response = _request_with_retry(
                "GET",
                "https://oauth2.googleapis.com/tokeninfo",
                params={"access_token": access_token},
                timeout=self.timeout,
                context="YouTube tokeninfo",
            )
            data = _json_or_error(response, "YouTube tokeninfo")
        except Exception:
            logger.warning("YouTube tokeninfo request failed; returning empty scope list.", exc_info=True)
            return []
        return _normalize_scope_list(data.get("scope"))


def _normalize_scope_list(value: object) -> list[str]:
    if isinstance(value, str):
        return [part.strip() for part in value.replace(",", " ").split() if part.strip()]
    if isinstance(value, list):
        return [str(part).strip() for part in value if str(part).strip()]
    return []


def _post_json(url: str, *, data: dict[str, Any], timeout: int, context: str) -> dict[str, Any]:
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
        raise RuntimeError(f"{context} lỗi: {payload.get('error')}")
    return payload if isinstance(payload, dict) else {}
