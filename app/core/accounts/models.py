from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from app.core.reup.models import normalize_platform


class SocialAccountStatus(StrEnum):
    DISCONNECTED = "disconnected"
    CONNECTED = "connected"
    TOKEN_EXPIRED = "token_expired"
    MISSING_PERMISSION = "missing_permission"
    API_ERROR = "api_error"


STATUS_LABELS = {
    SocialAccountStatus.DISCONNECTED.value: "Chưa kết nối",
    SocialAccountStatus.CONNECTED.value: "Đã kết nối",
    SocialAccountStatus.TOKEN_EXPIRED.value: "Token hết hạn",
    SocialAccountStatus.MISSING_PERMISSION.value: "Thiếu quyền",
    SocialAccountStatus.API_ERROR.value: "Lỗi API",
}


PLATFORM_LABELS = {
    "youtube": "YouTube",
    "facebook-reels": "Facebook",
    "tiktok": "TikTok",
}


@dataclass(slots=True)
class SocialAccount:
    id: str
    platform: str
    display_name: str = ""
    account_id: str = ""
    channel_id: str = ""
    page_id: str = ""
    open_id: str = ""
    avatar_url: str = ""
    access_token_encrypted: str = ""
    refresh_token_encrypted: str = ""
    token_expires_at: float = 0
    scopes: list[str] = field(default_factory=list)
    status: str = SocialAccountStatus.DISCONNECTED.value
    is_default: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: float = 0
    updated_at: float = 0
    last_checked_at: float = 0

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> SocialAccount:
        scopes = row.get("scopes") or []
        if not isinstance(scopes, list):
            scopes = []
        metadata = row.get("metadata") or {}
        if not isinstance(metadata, dict):
            metadata = {}
        return cls(
            id=str(row.get("id") or ""),
            platform=normalize_platform(str(row.get("platform") or "")),
            display_name=str(row.get("display_name") or ""),
            account_id=str(row.get("account_id") or ""),
            channel_id=str(row.get("channel_id") or ""),
            page_id=str(row.get("page_id") or ""),
            open_id=str(row.get("open_id") or ""),
            avatar_url=str(row.get("avatar_url") or ""),
            access_token_encrypted=str(row.get("access_token_encrypted") or ""),
            refresh_token_encrypted=str(row.get("refresh_token_encrypted") or ""),
            token_expires_at=float(row.get("token_expires_at") or 0),
            scopes=[str(item) for item in scopes if str(item).strip()],
            status=str(row.get("status") or SocialAccountStatus.DISCONNECTED.value),
            is_default=bool(row.get("is_default")),
            metadata=metadata,
            created_at=float(row.get("created_at") or 0),
            updated_at=float(row.get("updated_at") or 0),
            last_checked_at=float(row.get("last_checked_at") or 0),
        )

    def to_record(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "platform": normalize_platform(self.platform),
            "display_name": self.display_name,
            "account_id": self.account_id,
            "channel_id": self.channel_id,
            "page_id": self.page_id,
            "open_id": self.open_id,
            "avatar_url": self.avatar_url,
            "access_token_encrypted": self.access_token_encrypted,
            "refresh_token_encrypted": self.refresh_token_encrypted,
            "token_expires_at": self.token_expires_at,
            "scopes": self.scopes,
            "status": self.status,
            "is_default": self.is_default,
            "metadata": self.metadata,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "last_checked_at": self.last_checked_at,
        }

    @property
    def public_id(self) -> str:
        return self.channel_id or self.page_id or self.open_id or self.account_id or self.id

    @property
    def token_status_label(self) -> str:
        if self.status == SocialAccountStatus.TOKEN_EXPIRED.value:
            return "Hết hạn"
        if self.token_expires_at:
            return "Có hạn"
        return "Không rõ"

    @property
    def posting_permission_label(self) -> str:
        if bool(self.metadata.get("can_post")):
            return "OK có thể đăng"
        missing = self.metadata.get("missing_scopes") or []
        if missing:
            return "Thiếu " + ", ".join(str(item) for item in missing)
        if self.status == SocialAccountStatus.MISSING_PERMISSION.value:
            return "Thiếu quyền"
        return "Chưa kiểm tra"


def platform_label(platform: str) -> str:
    return PLATFORM_LABELS.get(normalize_platform(platform), platform)


def status_label(status: str) -> str:
    return STATUS_LABELS.get(str(status or ""), str(status or ""))


def account_db_id(platform: str, public_id: str) -> str:
    return f"{normalize_platform(platform)}:{str(public_id or '').strip()}"


def mask_secret(value: str) -> str:
    value = str(value or "")
    if not value:
        return ""
    if len(value) <= 8:
        return "***"
    return f"{value[:4]}...{value[-4:]}"
