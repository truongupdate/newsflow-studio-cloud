from __future__ import annotations

import pytest

from app.social_manager.auth import ApiKeyAuth
from app.social_manager.client import PostizHttpClient, PostizResponse
from app.social_manager.exceptions import PostizAuthError
from app.social_manager.oauth_flow import PostizOAuthFlow


class FakeCallbackServer:
    def __init__(self, *, state="state-123", code="code-abc", error="", callback_state=None):
        self.state = state
        self._code = code
        self._error = error
        self._callback_state = callback_state if callback_state is not None else state
        self.closed = False

    def wait_for_callback(self):
        from app.core.accounts.oauth_server import OAuthCallbackResult

        return OAuthCallbackResult(
            code=self._code, error=self._error, state=self._callback_state, redirect_uri="http://127.0.0.1:8765/callback"
        )

    def close(self):
        self.closed = True


class FakeTokenTransport:
    def __init__(self, response: PostizResponse):
        self.response = response
        self.calls: list[dict] = []

    def request(self, method, url, *, headers, timeout, json=None, data=None, files=None, params=None):
        self.calls.append({"method": method, "url": url, "json": json})
        return self.response


def _token_client(response):
    transport = FakeTokenTransport(response)
    client = PostizHttpClient("https://api.postiz.com", ApiKeyAuth(""), transport=transport)
    return client, transport


def test_authorize_url_contains_client_id_and_state():
    flow = PostizOAuthFlow(client_id="pca_x", client_secret="pcs_y")
    url = flow.authorize_url("state-1")
    assert "client_id=pca_x" in url
    assert "response_type=code" in url
    assert "state=state-1" in url
    assert url.startswith("https://platform.postiz.com/oauth/authorize")


def test_run_success_exchanges_code_for_token():
    client, transport = _token_client(
        PostizResponse(200, {"access_token": "pos_token", "id": "org1", "cus": "cus1"}, "", {})
    )
    opened = {}

    flow = PostizOAuthFlow(
        client_id="pca_x",
        client_secret="pcs_y",
        token_client=client,
        open_browser=lambda url: opened.setdefault("url", url),
        server_factory=lambda: FakeCallbackServer(),
    )
    result = flow.run()

    assert result.access_token == "pos_token"
    assert result.organization_id == "org1"
    assert "client_id=pca_x" in opened["url"]
    # token exchange posted the grant.
    assert transport.calls[0]["json"]["grant_type"] == "authorization_code"
    assert transport.calls[0]["url"].endswith("/oauth/token")


def test_run_rejects_state_mismatch_csrf():
    flow = PostizOAuthFlow(
        client_id="pca_x",
        client_secret="pcs_y",
        token_client=_token_client(PostizResponse(200, {"access_token": "pos"}, "", {}))[0],
        open_browser=lambda url: None,
        server_factory=lambda: FakeCallbackServer(state="A", callback_state="B"),
    )
    with pytest.raises(PostizAuthError, match="state"):
        flow.run()


def test_run_handles_access_denied():
    flow = PostizOAuthFlow(
        client_id="pca_x",
        client_secret="pcs_y",
        token_client=_token_client(PostizResponse(200, {}, "", {}))[0],
        open_browser=lambda url: None,
        server_factory=lambda: FakeCallbackServer(error="access_denied", code=""),
    )
    with pytest.raises(PostizAuthError, match="từ chối|access_denied"):
        flow.run()


def test_exchange_code_invalid_grant_raises_auth_error():
    client, _ = _token_client(
        PostizResponse(400, {"error": "invalid_grant"}, "", {})
    )
    flow = PostizOAuthFlow(client_id="pca_x", client_secret="pcs_y", token_client=client)
    with pytest.raises(PostizAuthError):
        flow.exchange_code("expired-code")


def test_exchange_code_missing_token_raises():
    client, _ = _token_client(PostizResponse(200, {"id": "org1"}, "", {}))
    flow = PostizOAuthFlow(client_id="pca_x", client_secret="pcs_y", token_client=client)
    with pytest.raises(PostizAuthError, match="access_token"):
        flow.exchange_code("code")
