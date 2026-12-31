from __future__ import annotations

import time

import pytest

from app.core.accounts.account_manager import AccountManager
from app.core.accounts.facebook_account import FACEBOOK_SCOPES, FacebookAccountProvider
from app.core.accounts.models import SocialAccount, SocialAccountStatus
from app.core.accounts.tiktok_account import TikTokAccountProvider
from app.core.accounts.token_store import AccountTokenStore
from app.core.accounts.youtube_account import YOUTUBE_SCOPES, YouTubeAccountProvider
from app.core.database import AppDatabase
from app.core.reup.models import ReupJob, ReupStatus
from app.core.reup.queue import ReupQueue
from app.core.reup.token_store import TokenVault


class FakeResponse:
    def __init__(self, payload=None, status_code: int = 200, text: str = ""):
        self.payload = payload if payload is not None else {}
        self.status_code = status_code
        self.text = text
        self.content = b"{}" if payload is not None else b""
        self.headers: dict[str, str] = {}

    def json(self):
        return self.payload


@pytest.fixture
def account_stack(tmp_path):
    database = AppDatabase(tmp_path / "accounts.sqlite")
    token_store = AccountTokenStore(tmp_path / "oauth_credentials.json")
    vault = TokenVault(tmp_path / "legacy_accounts.json")
    manager = AccountManager(database, token_store=token_store, legacy_vault=vault)
    return database, token_store, vault, manager


def test_youtube_check_refreshes_expired_token_before_upload(monkeypatch, account_stack):
    database, token_store, vault, _manager = account_stack
    token_store.save_credentials("youtube", {"client_id": "cid", "client_secret": "secret"})
    provider = YouTubeAccountProvider(database, token_store=token_store, legacy_vault=vault)
    account = SocialAccount(
        id="youtube:chan_1",
        platform="youtube",
        display_name="Old Channel",
        account_id="chan_1",
        channel_id="chan_1",
        token_expires_at=time.time() - 10,
        scopes=list(YOUTUBE_SCOPES),
        status=SocialAccountStatus.CONNECTED.value,
        metadata={"client_id": "cid", "can_post": True},
    )
    provider._upsert_account(account, access_token="old-token", refresh_token="refresh-token")
    calls: list[str] = []

    def fake_request(method, url, *, timeout, **kwargs):
        del timeout
        calls.append(f"{method} {url}")
        if url == "https://oauth2.googleapis.com/token":
            assert kwargs["data"]["refresh_token"] == "refresh-token"
            return FakeResponse(
                {
                    "access_token": "new-token",
                    "expires_in": 3600,
                    "scope": " ".join(YOUTUBE_SCOPES),
                }
            )
        if url == "https://oauth2.googleapis.com/tokeninfo":
            assert kwargs["params"]["access_token"] == "new-token"
            return FakeResponse({"scope": " ".join(YOUTUBE_SCOPES)})
        if url == "https://www.googleapis.com/youtube/v3/channels":
            assert kwargs["headers"]["Authorization"] == "Bearer new-token"
            return FakeResponse({"items": [{"id": "chan_1", "snippet": {"title": "New Channel"}}]})
        raise AssertionError(f"unexpected request {method} {url}")

    monkeypatch.setattr("app.core.accounts.youtube_account.requests.request", fake_request)

    result = provider.check_account(account.id)

    assert result["ok"] is True
    assert "POST https://oauth2.googleapis.com/token" in calls
    stored = SocialAccount.from_row(database.get_social_account(account.id))
    assert stored.status == SocialAccountStatus.CONNECTED.value
    assert stored.display_name == "New Channel"
    assert stored.token_expires_at > time.time()
    assert vault.load_account("youtube", account.id)["access_token"] == "new-token"


def test_missing_youtube_scope_is_blocked_before_queue_upload(monkeypatch, account_stack, tmp_path):
    database, token_store, vault, manager = account_stack
    provider = YouTubeAccountProvider(database, token_store=token_store, legacy_vault=vault)
    account = SocialAccount(
        id="youtube:chan_2",
        platform="youtube",
        display_name="Channel",
        account_id="chan_2",
        channel_id="chan_2",
        token_expires_at=time.time() + 3600,
        scopes=["https://www.googleapis.com/auth/youtube.readonly"],
        status=SocialAccountStatus.CONNECTED.value,
        metadata={"can_post": True},
    )
    provider._upsert_account(account, access_token="token", refresh_token="refresh")

    def fake_request(method, url, *, timeout, **kwargs):
        del method, timeout
        if url == "https://oauth2.googleapis.com/tokeninfo":
            return FakeResponse({"scope": "https://www.googleapis.com/auth/youtube.readonly"})
        if url == "https://www.googleapis.com/youtube/v3/channels":
            return FakeResponse({"items": [{"id": "chan_2", "snippet": {"title": "Channel"}}]})
        raise AssertionError(f"unexpected request {url}")

    monkeypatch.setattr("app.core.accounts.youtube_account.requests.request", fake_request)

    with pytest.raises(PermissionError, match="youtube.upload"):
        manager.ensure_ready_for_upload("youtube", account.id)

    video = tmp_path / "video.mp4"
    video.write_bytes(b"0" * 32)
    job = ReupJob(
        platform="youtube",
        account_id=account.id,
        video_path=str(video),
        title="Title",
        options={"rights_confirmed": True},
        max_retries=3,
        delay_seconds=0,
    )
    queue = ReupQueue(database, vault=vault, delay_seconds=0, account_manager=manager)
    job_id = queue.add_job(job)
    queue.run([job_id])
    row = database.get_reup_job(job_id)
    assert row["status"] == ReupStatus.FAILED.value
    assert row["attempts"] == 1
    assert "youtube.upload" in row["error_message"]


def test_facebook_page_token_check_does_not_require_user_page_list(monkeypatch, account_stack):
    database, token_store, vault, manager = account_stack
    provider = FacebookAccountProvider(database, token_store=token_store, legacy_vault=vault)
    account = SocialAccount(
        id="facebook-reels:page_1",
        platform="facebook-reels",
        display_name="Page",
        account_id="page_1",
        page_id="page_1",
        token_expires_at=time.time() + 3600,
        scopes=list(FACEBOOK_SCOPES),
        status=SocialAccountStatus.CONNECTED.value,
        metadata={"can_post": True, "graph_version": "v20.0"},
    )
    provider._upsert_account(account, access_token="page-token", refresh_token="user-token")

    def fake_request(method, url, *, timeout, **kwargs):
        del method, timeout, kwargs
        if url.endswith("/page_1"):
            return FakeResponse({"id": "page_1", "name": "Page"})
        if url.endswith("/me/permissions"):
            return FakeResponse({"data": [{"permission": scope, "status": "granted"} for scope in FACEBOOK_SCOPES]})
        if url.endswith("/me/accounts"):
            return FakeResponse({"data": []})
        raise AssertionError(f"unexpected request {url}")

    monkeypatch.setattr("app.core.accounts.facebook_account.requests.request", fake_request)

    result = provider.check_account(account.id)

    assert result["ok"] is True
    assert result["missing_scopes"] == []
    stored = SocialAccount.from_row(database.get_social_account(account.id))
    assert stored.status == SocialAccountStatus.CONNECTED.value
    assert stored.metadata["can_post"] is True
    assert manager.ensure_ready_for_upload("facebook-reels", account.id)["ok"] is True


def test_facebook_manual_page_token_rejects_user_token_for_page_id(monkeypatch, account_stack):
    database, token_store, vault, _manager = account_stack
    provider = FacebookAccountProvider(database, token_store=token_store, legacy_vault=vault)

    def fake_request(method, url, *, timeout, **kwargs):
        del method, timeout, kwargs
        if url.endswith("/page_1"):
            return FakeResponse({"id": "page_1", "name": "Page"})
        if url.endswith("/me"):
            return FakeResponse({"id": "user_1", "name": "Personal User"})
        raise AssertionError(f"unexpected request {url}")

    monkeypatch.setattr("app.core.accounts.facebook_account.requests.request", fake_request)

    with pytest.raises(ValueError, match="Page access token"):
        provider.save_manual_page_token(page_id="page_1", page_access_token="user-token")

    assert database.get_social_account("facebook-reels:page_1") is None


def test_facebook_check_account_marks_manual_user_token_as_missing_permission(
    monkeypatch, account_stack
):
    database, token_store, vault, manager = account_stack
    provider = FacebookAccountProvider(database, token_store=token_store, legacy_vault=vault)
    account = SocialAccount(
        id="facebook-reels:page_1",
        platform="facebook-reels",
        display_name="Page",
        account_id="page_1",
        page_id="page_1",
        token_expires_at=0,
        scopes=list(FACEBOOK_SCOPES),
        status=SocialAccountStatus.CONNECTED.value,
        metadata={
            "can_post": True,
            "graph_version": "v20.0",
            "manual_page_token": True,
        },
    )
    provider._upsert_account(account, access_token="user-token", refresh_token="")

    def fake_request(method, url, *, timeout, **kwargs):
        del method, timeout, kwargs
        if url.endswith("/page_1"):
            return FakeResponse({"id": "page_1", "name": "Page"})
        if url.endswith("/me"):
            return FakeResponse({"id": "user_1", "name": "Personal User"})
        raise AssertionError(f"unexpected request {url}")

    monkeypatch.setattr("app.core.accounts.facebook_account.requests.request", fake_request)

    result = provider.check_account(account.id)

    assert result["ok"] is False
    assert "page_token_mismatch" in result["missing_scopes"]
    stored = SocialAccount.from_row(database.get_social_account(account.id))
    assert stored.status == SocialAccountStatus.MISSING_PERMISSION.value
    assert stored.metadata["can_post"] is False
    assert "User token" in stored.metadata["last_error"]
    with pytest.raises(PermissionError, match="User token"):
        manager.ensure_ready_for_upload("facebook-reels", account.id)


def test_facebook_check_account_reads_real_page_token_scopes(monkeypatch, account_stack):
    database, token_store, vault, manager = account_stack
    provider = FacebookAccountProvider(database, token_store=token_store, legacy_vault=vault)
    account = SocialAccount(
        id="facebook-reels:page_1",
        platform="facebook-reels",
        display_name="Page",
        account_id="page_1",
        page_id="page_1",
        token_expires_at=0,
        scopes=list(FACEBOOK_SCOPES),
        status=SocialAccountStatus.CONNECTED.value,
        metadata={
            "can_post": True,
            "graph_version": "v20.0",
            "manual_page_token": True,
        },
    )
    provider._upsert_account(account, access_token="page-token", refresh_token="")

    def fake_request(method, url, *, timeout, **kwargs):
        del method, timeout, kwargs
        if url.endswith("/page_1"):
            return FakeResponse({"id": "page_1", "name": "Page"})
        if url.endswith("/me"):
            return FakeResponse({"id": "page_1", "name": "Page"})
        if url.endswith("/debug_token"):
            return FakeResponse(
                {
                    "data": {
                        "is_valid": True,
                        "type": "PAGE",
                        "profile_id": "page_1",
                        "scopes": ["pages_show_list", "pages_read_engagement", "public_profile"],
                    }
                }
            )
        raise AssertionError(f"unexpected request {url}")

    monkeypatch.setattr("app.core.accounts.facebook_account.requests.request", fake_request)

    result = provider.check_account(account.id)

    assert result["ok"] is False
    assert "pages_manage_posts" in result["missing_scopes"]
    stored = SocialAccount.from_row(database.get_social_account(account.id))
    assert stored.status == SocialAccountStatus.MISSING_PERMISSION.value
    assert stored.metadata["can_post"] is False
    assert stored.scopes == ["pages_show_list", "pages_read_engagement", "public_profile"]
    with pytest.raises(PermissionError, match="pages_manage_posts"):
        manager.ensure_ready_for_upload("facebook-reels", account.id)


def test_facebook_check_account_keeps_saved_page_token(monkeypatch, account_stack):
    database, token_store, vault, _manager = account_stack
    provider = FacebookAccountProvider(database, token_store=token_store, legacy_vault=vault)
    account = SocialAccount(
        id="facebook-reels:page_1",
        platform="facebook-reels",
        display_name="Old Page Name",
        account_id="page_1",
        page_id="page_1",
        scopes=list(FACEBOOK_SCOPES),
        status=SocialAccountStatus.CONNECTED.value,
        metadata={"can_post": True, "graph_version": "v20.0"},
    )
    provider._upsert_account(account, access_token="saved-page-token", refresh_token="user-token")

    def fake_request(method, url, *, timeout, **kwargs):
        del method, timeout
        if url.endswith("/page_1"):
            assert url == "https://graph.facebook.com/v25.0/page_1"
            assert kwargs["params"]["access_token"] == "saved-page-token"
            assert kwargs["params"]["fields"] == "id,name,username,link,picture"
            return FakeResponse({"id": "page_1", "name": "Latest Page Name"})
        if url.endswith("/debug_token"):
            assert url == "https://graph.facebook.com/v25.0/debug_token"
            return FakeResponse(
                {
                    "data": {
                        "is_valid": True,
                        "type": "PAGE",
                        "profile_id": "page_1",
                        "expires_at": 1_800_000_000,
                        "scopes": list(FACEBOOK_SCOPES),
                        "granular_scopes": [
                            {"scope": scope, "target_ids": ["page_1"]}
                            for scope in FACEBOOK_SCOPES
                        ],
                    }
                }
            )
        raise AssertionError(f"unexpected request {url}")

    monkeypatch.setattr("app.core.accounts.facebook_account.requests.request", fake_request)

    result = provider.check_account(account.id)

    assert result["display_name"] == "Latest Page Name"
    stored = SocialAccount.from_row(database.get_social_account(account.id))
    assert stored.display_name == "Latest Page Name"
    assert stored.metadata["can_post"] is True
    assert stored.metadata["graph_version"] == "v25.0"
    assert stored.token_expires_at == 1_800_000_000
    assert stored.access_token_encrypted == account.access_token_encrypted
    assert provider._decrypted_tokens(stored)[0] == "saved-page-token"
    assert vault.load_account("facebook-reels", account.id)["access_token"] == "saved-page-token"


def test_facebook_page_listing_v25_does_not_request_removed_tasks_field(monkeypatch, account_stack):
    database, token_store, vault, _manager = account_stack
    provider = FacebookAccountProvider(database, token_store=token_store, legacy_vault=vault)

    def fake_request(method, url, *, timeout, **kwargs):
        del method, timeout
        assert url == "https://graph.facebook.com/v25.0/me/accounts"
        assert kwargs["params"]["fields"] == "id,name,access_token,picture"
        return FakeResponse({"data": [{"id": "page_1", "name": "Page", "access_token": "page-token"}]})

    monkeypatch.setattr("app.core.accounts.facebook_account.requests.request", fake_request)

    assert provider._pages("user-token", "v25.0")[0]["id"] == "page_1"


def test_tiktok_missing_post_scope_is_not_ready(account_stack, monkeypatch):
    database, token_store, vault, manager = account_stack
    provider = TikTokAccountProvider(database, token_store=token_store, legacy_vault=vault)
    account = SocialAccount(
        id="tiktok:open_1",
        platform="tiktok",
        display_name="TikTok",
        account_id="open_1",
        open_id="open_1",
        token_expires_at=time.time() + 3600,
        scopes=["user.info.basic"],
        status=SocialAccountStatus.CONNECTED.value,
        metadata={"can_post": True},
    )
    provider._upsert_account(account, access_token="token", refresh_token="refresh")

    def fake_request(method, url, *, timeout, **kwargs):
        del method, timeout, kwargs
        if url == "https://open.tiktokapis.com/v2/user/info/":
            return FakeResponse({"data": {"user": {"open_id": "open_1", "display_name": "TikTok"}}})
        raise AssertionError(f"unexpected request {url}")

    monkeypatch.setattr("app.core.accounts.tiktok_account.requests.request", fake_request)

    result = provider.check_account(account.id)

    assert result["ok"] is False
    assert "video.publish hoặc video.upload" in result["missing_scopes"]
    with pytest.raises(PermissionError, match="video.publish"):
        manager.ensure_ready_for_upload("tiktok", account.id)
