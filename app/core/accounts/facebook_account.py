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
from app.core.facebook_graph import FACEBOOK_GRAPH_VERSION, normalize_facebook_graph_version
from app.core.http_retry import is_retryable_http_status, response_retry_reason, run_with_retry

logger = logging.getLogger(__name__)
FACEBOOK_SCOPES = ("pages_show_list", "pages_read_engagement", "pages_manage_posts")
DEFAULT_GRAPH_VERSION = FACEBOOK_GRAPH_VERSION


class FacebookAccountProvider(SocialAccountProvider):
    platform = "facebook-reels"
    required_scopes = FACEBOOK_SCOPES

    def start_login(self, *, account_label: str = "") -> list[SocialAccount]:
        credentials = self.token_store.load_credentials(self.platform)
        app_id = credentials.get("app_id", "").strip()
        app_secret = credentials.get("app_secret", "").strip()
        version = normalize_facebook_graph_version(credentials.get("graph_version"))
        if not app_id or not app_secret:
            raise ValueError("Facebook cáº§n FACEBOOK_APP_ID/FACEBOOK_APP_SECRET hoáº·c cáº¥u hÃ¬nh OAuth trong popup.")
        server = create_local_oauth_server(path="/callback")
        try:
            params = {
                "client_id": app_id,
                "redirect_uri": server.redirect_uri,
                "response_type": "code",
                "scope": ",".join(FACEBOOK_SCOPES),
                "state": server.state,
            }
            webbrowser.open(f"https://www.facebook.com/{version}/dialog/oauth?" + urllib.parse.urlencode(params))
            callback = server.wait_for_callback()
        finally:
            server.close()
        if callback.error:
            raise RuntimeError(f"Facebook OAuth lá»—i: {callback.error}")
        if not callback.code:
            raise RuntimeError("KhÃ´ng nháº­n Ä‘Æ°á»£c OAuth code tá»« Facebook.")
        return self.handle_oauth_callback(callback.code, server.redirect_uri, account_label=account_label)

    def handle_oauth_callback(self, code: str, redirect_uri: str, *, account_label: str = "") -> list[SocialAccount]:
        credentials = self.token_store.load_credentials(self.platform)
        app_id = credentials.get("app_id", "").strip()
        app_secret = credentials.get("app_secret", "").strip()
        version = normalize_facebook_graph_version(credentials.get("graph_version"))
        token_data = _get_json(
            f"https://graph.facebook.com/{version}/oauth/access_token",
            params={
                "client_id": app_id,
                "client_secret": app_secret,
                "redirect_uri": redirect_uri,
                "code": code,
            },
            timeout=self.timeout,
            context="Facebook OAuth token",
        )
        user_token = str(token_data.get("access_token") or "")
        expires_at = time.time() + int(token_data.get("expires_in") or 0) if token_data.get("expires_in") else 0
        try:
            long_lived = _get_json(
                f"https://graph.facebook.com/{version}/oauth/access_token",
                params={
                    "grant_type": "fb_exchange_token",
                    "client_id": app_id,
                    "client_secret": app_secret,
                    "fb_exchange_token": user_token,
                },
                timeout=self.timeout,
                context="Facebook long-lived token",
            )
            if long_lived.get("access_token"):
                user_token = str(long_lived.get("access_token"))
                expires_at = (
                    time.time() + int(long_lived.get("expires_in") or 0) if long_lived.get("expires_in") else expires_at
                )
        except Exception:
            logger.warning("Facebook long-lived token exchange failed; using original token.", exc_info=True)
        permission_info = self._user_permissions(user_token, version)
        scopes = permission_info.get("granted_scopes") or []
        missing = [scope for scope in FACEBOOK_SCOPES if scope not in scopes]
        pages = self._pages(user_token, version)
        if not pages:
            raise RuntimeError("Facebook khÃ´ng tráº£ Page nÃ o. HÃ£y kiá»ƒm tra quyá»n pages_show_list vÃ  Page báº¡n quáº£n lÃ½.")
        saved: list[SocialAccount] = []
        for page in pages:
            page_id = str(page.get("id") or "")
            if not page_id:
                continue
            page_token = str(page.get("access_token") or "")
            tasks = page.get("tasks") or []
            can_create = not tasks or "CREATE_CONTENT" in tasks or "MANAGE" in tasks
            status = (
                SocialAccountStatus.CONNECTED.value
                if page_token and not missing and can_create
                else SocialAccountStatus.MISSING_PERMISSION.value
            )
            picture = page.get("picture") or {}
            picture_data = picture.get("data") if isinstance(picture, dict) else {}
            account = SocialAccount(
                id=account_db_id(self.platform, page_id),
                platform=self.platform,
                display_name=str(page.get("name") or account_label or page_id),
                account_id=page_id,
                page_id=page_id,
                avatar_url=str((picture_data or {}).get("url") or ""),
                token_expires_at=expires_at,
                scopes=scopes,
                status=status,
                last_checked_at=time.time(),
                metadata={
                    "can_post": bool(page_token and not missing and can_create),
                    "missing_scopes": missing,
                    "page_tasks": tasks,
                    "graph_version": version,
                },
            )
            saved.append(
                self._upsert_account(
                    account,
                    access_token=page_token,
                    refresh_token=user_token,
                    sync_legacy=True,
                    legacy_payload={"graph_version": version, "page_id": page_id},
                )
            )
        return saved

    def refresh_token(self, account_id: str) -> SocialAccount:
        account = self._load_account(account_id)
        credentials = self.token_store.load_credentials(self.platform)
        app_id = credentials.get("app_id", "").strip()
        app_secret = credentials.get("app_secret", "").strip()
        version = normalize_facebook_graph_version(
            account.metadata.get("graph_version") or credentials.get("graph_version") or DEFAULT_GRAPH_VERSION
        )
        _page_token, user_token = self._decrypted_tokens(account)
        if not user_token or not app_id or not app_secret:
            message = "Facebook thiáº¿u user token/app secret Ä‘á»ƒ lÃ m má»›i token."
            self._mark_token_expired(account, message)
            raise RuntimeError(message)
        data = _get_json(
            f"https://graph.facebook.com/{version}/oauth/access_token",
            params={
                "grant_type": "fb_exchange_token",
                "client_id": app_id,
                "client_secret": app_secret,
                "fb_exchange_token": user_token,
            },
            timeout=self.timeout,
            context="Facebook refresh token",
        )
        new_user_token = str(data.get("access_token") or user_token)
        pages = self._pages(new_user_token, version)
        page = next((item for item in pages if str(item.get("id") or "") == account.page_id), None)
        if not page:
            message = "KhÃ´ng cÃ²n tÃ¬m tháº¥y Page trong danh sÃ¡ch Page cá»§a tÃ i khoáº£n Facebook. HÃ£y kiá»ƒm tra quyá»n Page hoáº·c káº¿t ná»‘i láº¡i."
            self._mark_checked(
                account,
                status=SocialAccountStatus.MISSING_PERMISSION.value,
                metadata={
                    "can_post": False,
                    "missing_scopes": ["page_access"],
                    "graph_version": version,
                    "last_error": message,
                },
            )
            raise RuntimeError(message)
        page_token = str(page.get("access_token") or "")
        tasks = page.get("tasks") or []
        can_create = not tasks or "CREATE_CONTENT" in tasks or "MANAGE" in tasks
        account.status = (
            SocialAccountStatus.CONNECTED.value
            if page_token and can_create
            else SocialAccountStatus.MISSING_PERMISSION.value
        )
        account.last_checked_at = time.time()
        account.metadata.update(
            {
                "can_post": bool(page_token and can_create),
                "missing_scopes": [] if can_create else ["page_task:CREATE_CONTENT"],
                "page_tasks": tasks,
                "graph_version": version,
                "last_error": "" if page_token and can_create else "Page khÃ´ng cÃ²n quyá»n táº¡o ná»™i dung.",
            }
        )
        account.token_expires_at = (
            time.time() + int(data.get("expires_in") or 0) if data.get("expires_in") else account.token_expires_at
        )
        return self._upsert_account(
            account,
            access_token=page_token,
            refresh_token=new_user_token,
            legacy_payload={"graph_version": version, "page_id": account.page_id},
        )

    def check_account(self, account_id: str) -> dict[str, Any]:
        # Session checks validate the currently stored Page token in place;
        # token rotation remains an explicit refresh action.
        account = self._load_account(account_id)
        page_token, user_token = self._decrypted_tokens(account)
        version = normalize_facebook_graph_version(
            account.metadata.get("graph_version")
            or self.token_store.load_credentials(self.platform).get("graph_version")
            or DEFAULT_GRAPH_VERSION
        )
        if not page_token:
            message = "Facebook Page token trá»‘ng hoáº·c Ä‘Ã£ máº¥t."
            self._mark_token_expired(account, message)
            raise RuntimeError(message)
        try:
            # A session check must validate the Page token currently stored for
            # this account. Never use a token typed into the UI or rotate the
            # saved token as a side effect of checking it.
            page = _get_json(
                f"https://graph.facebook.com/{version}/{account.page_id or account.account_id}",
                params={
                    "fields": "id,name,username,link,picture",
                    "access_token": page_token,
                },
                timeout=self.timeout,
                context="Facebook Page info",
            )
        except Exception as exc:
            message = str(exc)
            stored = self._mark_api_error(account, message)
            return {
                "ok": False,
                "status": stored.status,
                "display_name": stored.display_name,
                "page_id": stored.page_id,
                "scopes": stored.scopes,
                "missing_scopes": stored.metadata.get("missing_scopes") or [],
                "message": message,
            }
        known_page_id = str(account.page_id or account.account_id or "")
        if not user_token:
            token_page_id = self._page_token_subject_id(page_token, version)
            if known_page_id and token_page_id and token_page_id != known_page_id:
                message = (
                    "Facebook token dang la User token hoac Page token cua "
                    f"{token_page_id}, khong phai Page da luu {known_page_id}. "
                    "Hay ket noi lai bang dung Page access token."
                )
                stored = self._mark_checked(
                    account,
                    status=SocialAccountStatus.MISSING_PERMISSION.value,
                    metadata={
                        "can_post": False,
                        "missing_scopes": ["page_token_mismatch"],
                        "graph_version": version,
                        "last_error": message,
                    },
                )
                return {
                    "ok": False,
                    "status": stored.status,
                    "display_name": stored.display_name,
                    "page_id": stored.page_id,
                    "scopes": stored.scopes,
                    "missing_scopes": ["page_token_mismatch"],
                    "message": message,
                }
        try:
            permission_info = self._page_token_permissions(
                page_token,
                version,
                page_id=known_page_id,
            )
        except Exception:
            # Older Graph setups may reject debug_token for a Page token. The
            # stored user token can still report granted app scopes, but it is
            # never used to replace or update the saved Page token.
            permission_info = self._user_permissions(user_token, version) if user_token else {"granted_scopes": []}
        if permission_info.get("is_valid") is False:
            message = "Facebook Page token đã hết hạn hoặc bị thu hồi."
            stored = self._mark_token_expired(account, message)
            return {
                "ok": False,
                "status": stored.status,
                "display_name": stored.display_name,
                "page_id": stored.page_id,
                "scopes": stored.scopes,
                "missing_scopes": ["token_invalid"],
                "message": message,
            }
        scopes = permission_info.get("granted_scopes")
        if scopes is None:
            scopes = account.scopes
        token_subject_id = str(permission_info.get("profile_id") or "")
        if known_page_id and token_subject_id and token_subject_id != known_page_id:
            message = (
                f"Facebook token đang trỏ tới Page {token_subject_id}, "
                f"không khớp Page đã lưu {known_page_id}."
            )
            stored = self._mark_checked(
                account,
                status=SocialAccountStatus.MISSING_PERMISSION.value,
                metadata={
                    "can_post": False,
                    "missing_scopes": ["page_token_mismatch"],
                    "graph_version": version,
                    "last_error": message,
                },
            )
            return {
                "ok": False,
                "status": stored.status,
                "display_name": stored.display_name,
                "page_id": stored.page_id,
                "scopes": stored.scopes,
                "missing_scopes": ["page_token_mismatch"],
                "message": message,
            }
        missing = self._missing_required_scopes(scopes)
        page_tasks = page.get("tasks") or account.metadata.get("page_tasks") or []
        page_id = str(page.get("id") or "")
        if not page_id:
            message = "KhÃ´ng Ä‘á»c Ä‘Æ°á»£c Page Facebook. HÃ£y kiá»ƒm tra Page access token hoáº·c káº¿t ná»‘i láº¡i."
            stored = self._mark_api_error(account, message)
            return {
                "ok": False,
                "status": stored.status,
                "display_name": stored.display_name,
                "page_id": stored.page_id,
                "scopes": stored.scopes,
                "missing_scopes": missing,
                "message": message,
            }
        if known_page_id and known_page_id != page_id:
            message = f"Token Facebook Ä‘ang trá» tá»›i Page {page_id}, khÃ´ng khá»›p Page Ä‘Ã£ lÆ°u {known_page_id}."
            stored = self._mark_api_error(account, message)
            return {
                "ok": False,
                "status": stored.status,
                "display_name": stored.display_name,
                "page_id": stored.page_id,
                "scopes": stored.scopes,
                "missing_scopes": missing,
                "message": message,
            }
        missing = list(dict.fromkeys(str(item) for item in missing if str(item).strip()))
        status = (
            SocialAccountStatus.MISSING_PERMISSION.value
            if missing or not page_token
            else SocialAccountStatus.CONNECTED.value
        )
        picture = page.get("picture") or {}
        picture_data = picture.get("data") if isinstance(picture, dict) else {}
        account.display_name = str(page.get("name") or account.display_name)
        account.page_id = page_id
        account.account_id = account.page_id
        account.avatar_url = str((picture_data or {}).get("url") or account.avatar_url)
        account.scopes = scopes
        account.status = status
        account.last_checked_at = time.time()
        expires_at = int(permission_info.get("expires_at") or 0)
        if expires_at > 0:
            account.token_expires_at = float(expires_at)
        can_post = not missing and bool(page_token)
        account.metadata.update(
            {
                "can_post": can_post,
                "missing_scopes": missing,
                "page_tasks": page_tasks,
                "graph_version": version,
                "last_error": ""
                if can_post
                else "Page thiáº¿u quyá»n Ä‘Äƒng bÃ i hoáº·c khÃ´ng cÃ²n náº±m trong danh sÃ¡ch Page quáº£n lÃ½.",
            }
        )
        stored = self._upsert_account(
            account,
            legacy_payload={"graph_version": version, "page_id": account.page_id},
        )
        return {
            "ok": can_post,
            "status": stored.status,
            "display_name": stored.display_name,
            "page_id": stored.page_id,
            "scopes": stored.scopes,
            "missing_scopes": missing,
            "message": "OK cÃ³ thá»ƒ Ä‘Äƒng"
            if can_post
            else "Page thiáº¿u quyá»n Ä‘Äƒng bÃ i, quyá»n Ä‘á»c Page hoáº·c quyá»n táº¡o ná»™i dung.",
        }

    def get_account_info(self, account_id: str) -> dict[str, Any]:
        return self.check_account(account_id)

    def save_manual_page_token(
        self,
        *,
        page_id: str,
        page_access_token: str,
        page_name: str = "",
        graph_version: str = DEFAULT_GRAPH_VERSION,
    ) -> SocialAccount:
        """Save a manually supplied Page access token after validating the Page."""

        page_id = str(page_id or "").strip()
        page_access_token = str(page_access_token or "").strip()
        graph_version = normalize_facebook_graph_version(graph_version)
        if not page_access_token:
            raise ValueError("Facebook Page access token is required.")
        token_subject = _get_json(
            f"https://graph.facebook.com/{graph_version}/me",
            params={"fields": "id,name,username,link,picture", "access_token": page_access_token},
            timeout=self.timeout,
            context="Facebook Page token identity check",
        )
        # When page_id is missing, ask Facebook who this token belongs to.
        # A Page access token resolves /me to the Page itself, so we get id+name
        # without the user having to type them in.
        if page_id:
            page = _get_json(
                f"https://graph.facebook.com/{graph_version}/{page_id}",
                params={"fields": "id,name,username,link,picture", "access_token": page_access_token},
                timeout=self.timeout,
                context="Facebook manual Page token check",
            )
        else:
            page = token_subject
        resolved_page_id = str(page.get("id") or page_id)
        if not resolved_page_id:
            raise ValueError(
                "KhÃ´ng tá»± láº¥y Ä‘Æ°á»£c Page ID tá»« token. HÃ£y Ä‘áº£m báº£o Ä‘Ã¢y lÃ  Page access token (khÃ´ng pháº£i User token)."
            )
        token_subject_id = str(token_subject.get("id") or "")
        if token_subject_id and token_subject_id != resolved_page_id:
            raise ValueError(
                "Facebook Page access token khÃ´ng khá»›p Page ID Ä‘Ã£ nháº­p. "
                f"Token Ä‘ang trá» tá»›i {token_subject_id}, cÃ²n Page Ä‘Ã£ nháº­p lÃ  {resolved_page_id}. "
                "HÃ£y dÃ¡n Ä‘Ãºng Page access token, khÃ´ng dÃ¹ng User token."
            )
        picture = page.get("picture") or {}
        picture_data = picture.get("data") if isinstance(picture, dict) else {}
        account = SocialAccount(
            id=account_db_id(self.platform, resolved_page_id),
            platform=self.platform,
            display_name=str(page.get("name") or page_name or resolved_page_id),
            account_id=resolved_page_id,
            page_id=resolved_page_id,
            avatar_url=str((picture_data or {}).get("url") or ""),
            scopes=list(FACEBOOK_SCOPES),
            status=SocialAccountStatus.CONNECTED.value,
            last_checked_at=time.time(),
            metadata={
                "can_post": True,
                "manual_page_token": True,
                "missing_scopes": [],
                "page_tasks": [],
                "graph_version": graph_version,
                "last_error": "",
            },
        )
        return self._upsert_account(
            account,
            access_token=page_access_token,
            refresh_token="",
            sync_legacy=True,
            legacy_payload={"graph_version": graph_version, "page_id": resolved_page_id},
        )

    def _ensure_valid_token(self, account_id: str) -> SocialAccount:
        account = self._load_account(account_id)
        if account.token_expires_at and account.token_expires_at <= time.time() + 60:
            return self.refresh_token(account_id)
        return account

    def _pages(self, user_token: str, version: str) -> list[dict[str, Any]]:
        data = _get_json(
            f"https://graph.facebook.com/{version}/me/accounts",
            params={"fields": "id,name,access_token,picture", "access_token": user_token},
            timeout=self.timeout,
            context="Facebook /me/accounts",
        )
        pages = data.get("data") or []
        return [item for item in pages if isinstance(item, dict)]

    def _user_permissions(self, user_token: str, version: str) -> dict[str, Any]:
        if not user_token:
            return {"granted_scopes": []}
        try:
            data = _get_json(
                f"https://graph.facebook.com/{version}/me/permissions",
                params={"access_token": user_token},
                timeout=self.timeout,
                context="Facebook permissions",
            )
        except Exception:
            logger.warning("Facebook permission lookup failed; assuming no granted scopes.", exc_info=True)
            return {"granted_scopes": []}
        granted: list[str] = []
        declined: list[str] = []
        for item in data.get("data") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("permission") or "")
            if item.get("status") == "granted":
                granted.append(name)
            elif name:
                declined.append(name)
        return {"granted_scopes": granted, "declined_scopes": declined}

    def _page_token_permissions(
        self,
        page_token: str,
        version: str,
        *,
        page_id: str = "",
    ) -> dict[str, Any]:
        data = _get_json(
            f"https://graph.facebook.com/{version}/debug_token",
            params={"input_token": page_token, "access_token": page_token},
            timeout=self.timeout,
            context="Facebook Page token permissions",
        ).get("data")
        token_data = data if isinstance(data, dict) else {}
        granular_scopes = token_data.get("granular_scopes") or []
        granted: list[str] = []
        if granular_scopes:
            for item in granular_scopes:
                if not isinstance(item, dict):
                    continue
                scope = str(item.get("scope") or "").strip()
                target_ids = [str(target) for target in item.get("target_ids") or []]
                if scope and (not page_id or not target_ids or page_id in target_ids):
                    granted.append(scope)
        else:
            granted = [str(item) for item in token_data.get("scopes") or [] if str(item).strip()]
        return {
            "granted_scopes": granted,
            "is_valid": token_data.get("is_valid"),
            "token_type": token_data.get("type"),
            "profile_id": token_data.get("profile_id"),
            "expires_at": token_data.get("expires_at"),
            "data_access_expires_at": token_data.get("data_access_expires_at"),
        }

    def _page_token_subject_id(self, page_access_token: str, version: str) -> str:
        """Return the Page id a Page token represents, or another subject id.

        A real Page access token resolves ``/me`` to that Page. A common setup
        mistake is pasting a User token while also entering a Page ID; reading
        ``/{page_id}`` can still work, but video publish fails later with
        ``(#100) No permission to publish the video``. This check catches that
        mismatch before upload.
        """

        subject = _get_json(
            f"https://graph.facebook.com/{version}/me",
            params={"fields": "id,name", "access_token": page_access_token},
            timeout=self.timeout,
            context="Facebook Page token identity check",
        )
        return str(subject.get("id") or "")


def _get_json(url: str, *, params: dict[str, Any], timeout: int, context: str) -> dict[str, Any]:
    response = _request_with_retry("GET", url, params=params, timeout=timeout, context=context)
    if response.status_code >= 400:
        raise RuntimeError(f"{context} lá»—i HTTP {response.status_code}: {response.text[:600]}")
    if not response.content:
        return {}
    try:
        payload = response.json()
    except ValueError as exc:
        raise RuntimeError(f"{context} khÃ´ng tráº£ JSON há»£p lá»‡.") from exc
    if isinstance(payload, dict) and payload.get("error"):
        raise RuntimeError(f"{context} lá»—i: {payload.get('error')}")
    return payload if isinstance(payload, dict) else {}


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
