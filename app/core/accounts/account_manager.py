from __future__ import annotations

import time
from abc import ABC, abstractmethod
from typing import Any

from app.core.accounts.models import SocialAccount, SocialAccountStatus, status_label
from app.core.accounts.token_store import AccountTokenStore
from app.core.database import AppDatabase
from app.core.reup.models import normalize_platform
from app.core.reup.token_store import TokenVault


class SocialAccountProvider(ABC):
    platform = ""
    required_scopes: tuple[str, ...] = ()

    def __init__(
        self,
        database: AppDatabase,
        *,
        token_store: AccountTokenStore | None = None,
        legacy_vault: TokenVault | None = None,
        timeout: int = 120,
    ):
        self.database = database
        self.token_store = token_store or AccountTokenStore()
        self.legacy_vault = legacy_vault or TokenVault()
        self.timeout = timeout

    @abstractmethod
    def start_login(self, *, account_label: str = "") -> list[SocialAccount]:
        raise NotImplementedError

    @abstractmethod
    def handle_oauth_callback(self, code: str, redirect_uri: str, *, account_label: str = "") -> list[SocialAccount]:
        raise NotImplementedError

    @abstractmethod
    def refresh_token(self, account_id: str) -> SocialAccount:
        raise NotImplementedError

    @abstractmethod
    def check_account(self, account_id: str) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    def get_account_info(self, account_id: str) -> dict[str, Any]:
        raise NotImplementedError

    def revoke_account(self, account_id: str) -> None:
        self.database.delete_social_account(account_id)
        self.legacy_vault.delete_account(self.platform, account_id)

    def list_accounts(self) -> list[SocialAccount]:
        return [SocialAccount.from_row(row) for row in self.database.list_social_accounts(self.platform)]

    def set_default_account(self, account_id: str) -> None:
        self.database.set_default_social_account(self.platform, account_id)
        account = self._load_account(account_id)
        access_token, refresh_token = self._decrypted_tokens(account)
        self.sync_legacy_account(account, access_token=access_token, refresh_token=refresh_token, alias="default")

    def sync_legacy_account(
        self,
        account: SocialAccount,
        *,
        access_token: str = "",
        refresh_token: str = "",
        alias: str = "",
        legacy_payload: dict[str, Any] | None = None,
    ) -> None:
        payload = self.legacy_vault.load_account(account.platform, account.id)
        payload.update(dict(account.metadata.get("legacy_payload") or {}))
        payload.update(dict(legacy_payload or {}))
        if access_token:
            payload["access_token"] = access_token
            if account.platform == "tiktok":
                payload["user_access_token"] = access_token
            if account.platform == "facebook-reels":
                payload["page_access_token"] = access_token
        if refresh_token:
            payload["refresh_token"] = refresh_token
            if account.platform == "facebook-reels":
                payload["user_access_token"] = refresh_token
        payload.update(
            {
                "display_name": account.display_name,
                "account_id": account.account_id,
                "channel_id": account.channel_id,
                "page_id": account.page_id,
                "open_id": account.open_id,
                "avatar_url": account.avatar_url,
                "expires_at": account.token_expires_at,
                "scopes": account.scopes,
                "status": account.status,
            }
        )
        self.legacy_vault.save_account(account.platform, alias or account.id, payload)

    def _load_account(self, account_id: str) -> SocialAccount:
        row = self.database.get_social_account(account_id)
        if not row:
            raise ValueError("Không tìm thấy tài khoản đã kết nối.")
        return SocialAccount.from_row(row)

    def _decrypted_tokens(self, account: SocialAccount) -> tuple[str, str]:
        return (
            self.token_store.decrypt(account.access_token_encrypted),
            self.token_store.decrypt(account.refresh_token_encrypted),
        )

    def _status_from_scopes(self, scopes: list[str]) -> str:
        missing = self._missing_required_scopes(scopes)
        return SocialAccountStatus.MISSING_PERMISSION.value if missing else SocialAccountStatus.CONNECTED.value

    def _missing_required_scopes(self, scopes: list[str]) -> list[str]:
        granted = {str(scope).strip() for scope in scopes if str(scope).strip()}
        return [scope for scope in self.required_scopes if scope not in granted]

    def _mark_token_expired(self, account: SocialAccount, message: str) -> SocialAccount:
        return self._mark_checked(
            account,
            status=SocialAccountStatus.TOKEN_EXPIRED.value,
            metadata={"can_post": False, "last_error": message},
        )

    def _mark_api_error(self, account: SocialAccount, message: str) -> SocialAccount:
        return self._mark_checked(
            account,
            status=SocialAccountStatus.API_ERROR.value,
            metadata={"can_post": False, "last_error": message},
        )

    def _upsert_account(
        self,
        account: SocialAccount,
        *,
        access_token: str = "",
        refresh_token: str = "",
        legacy_payload: dict[str, Any] | None = None,
        sync_legacy: bool = True,
    ) -> SocialAccount:
        if access_token:
            account.access_token_encrypted = self.token_store.encrypt(access_token)
        if refresh_token:
            account.refresh_token_encrypted = self.token_store.encrypt(refresh_token)
        self.database.upsert_social_account(account.to_record())
        stored = self._load_account(account.id)
        if sync_legacy:
            self.sync_legacy_account(
                stored,
                access_token=access_token,
                refresh_token=refresh_token,
                legacy_payload=legacy_payload,
            )
        return stored

    def _mark_checked(
        self, account: SocialAccount, *, status: str, metadata: dict[str, Any] | None = None
    ) -> SocialAccount:
        next_metadata = dict(account.metadata)
        if metadata:
            next_metadata.update(metadata)
        account.status = status
        account.last_checked_at = time.time()
        account.metadata = next_metadata
        self.database.upsert_social_account(account.to_record())
        return self._load_account(account.id)


class AccountManager:
    def __init__(
        self,
        database: AppDatabase | None = None,
        *,
        token_store: AccountTokenStore | None = None,
        legacy_vault: TokenVault | None = None,
    ):
        self.database = database or AppDatabase()
        self.token_store = token_store or AccountTokenStore()
        self.legacy_vault = legacy_vault or TokenVault()

    def provider(self, platform: str) -> SocialAccountProvider:
        normalized = normalize_platform(platform)
        if normalized == "youtube":
            from app.core.accounts.youtube_account import YouTubeAccountProvider

            return YouTubeAccountProvider(self.database, token_store=self.token_store, legacy_vault=self.legacy_vault)
        if normalized == "facebook-reels":
            from app.core.accounts.facebook_account import FacebookAccountProvider

            return FacebookAccountProvider(self.database, token_store=self.token_store, legacy_vault=self.legacy_vault)
        if normalized == "tiktok":
            from app.core.accounts.tiktok_account import TikTokAccountProvider

            return TikTokAccountProvider(self.database, token_store=self.token_store, legacy_vault=self.legacy_vault)
        raise ValueError(f"Nền tảng không hỗ trợ: {platform}")

    def list_accounts(self, platform: str = "") -> list[SocialAccount]:
        if platform:
            return [
                SocialAccount.from_row(row) for row in self.database.list_social_accounts(normalize_platform(platform))
            ]
        return [SocialAccount.from_row(row) for row in self.database.list_social_accounts()]

    def start_login(self, platform: str, *, account_label: str = "") -> list[SocialAccount]:
        return self.provider(platform).start_login(account_label=account_label)

    def check_account(self, platform: str, account_id: str) -> dict[str, Any]:
        return self.provider(platform).check_account(account_id)

    def refresh_token(self, platform: str, account_id: str) -> SocialAccount:
        return self.provider(platform).refresh_token(account_id)

    def ensure_ready_for_upload(self, platform: str, account_id: str) -> dict[str, Any]:
        normalized = normalize_platform(platform)
        account_id = str(account_id or "").strip()
        if not account_id:
            raise ValueError("Chưa chọn tài khoản đăng.")
        row = self.database.get_social_account(account_id)
        if not row:
            return {
                "ok": True,
                "status": "legacy_unchecked",
                "message": "Tài khoản legacy/manual: sẽ kiểm tra bằng uploader trước khi upload.",
            }
        account = SocialAccount.from_row(row)
        if normalize_platform(account.platform) != normalized:
            raise ValueError(f"Tài khoản {account_id} không thuộc nền tảng {normalized}.")
        result = self.provider(normalized).check_account(account_id)
        stored_row = self.database.get_social_account(account_id)
        stored = SocialAccount.from_row(stored_row) if stored_row else account
        ok = (
            bool(result.get("ok"))
            and stored.status == SocialAccountStatus.CONNECTED.value
            and bool(stored.metadata.get("can_post"))
        )
        if ok:
            return result
        missing = result.get("missing_scopes") or stored.metadata.get("missing_scopes") or []
        message = str(result.get("message") or stored.metadata.get("last_error") or status_label(stored.status))
        if missing:
            message = f"{message} Thiếu quyền: {', '.join(str(item) for item in missing)}."
        raise PermissionError(message)

    def delete_account(self, platform: str, account_id: str) -> None:
        self.provider(platform).revoke_account(account_id)

    def set_default_account(self, platform: str, account_id: str) -> None:
        self.provider(platform).set_default_account(account_id)

    def save_credentials(self, platform: str, values: dict[str, str]) -> None:
        self.token_store.save_credentials(platform, values)

    def load_credentials(self, platform: str) -> dict[str, str]:
        return self.token_store.load_credentials(platform)
