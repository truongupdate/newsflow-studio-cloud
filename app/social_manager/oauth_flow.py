"""Postiz OAuth2 Authorization Code flow.

Reuses the app's loopback callback server (CSRF ``state``, localhost bind) to
receive the redirect, then exchanges the code for a ``pos_...`` token via
``POST {BACKEND_URL}/oauth/token``. No per-platform OAuth is implemented here —
this only authorises *our app* against Postiz.
"""
from __future__ import annotations

import webbrowser
from dataclasses import dataclass
from urllib.parse import urlencode

from app.core.accounts.oauth_server import create_local_oauth_server
from app.social_manager.auth import DEFAULT_BACKEND_URL, DEFAULT_FRONTEND_URL
from app.social_manager.client import PostizHttpClient
from app.social_manager.exceptions import PostizAuthError, PostizError


@dataclass(slots=True)
class OAuthResult:
    access_token: str
    organization_id: str = ""
    customer_id: str = ""


class PostizOAuthFlow:
    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        frontend_url: str = DEFAULT_FRONTEND_URL,
        backend_url: str = DEFAULT_BACKEND_URL,
        token_client: PostizHttpClient | None = None,
        open_browser=webbrowser.open,
        server_factory=create_local_oauth_server,
    ) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self.frontend_url = frontend_url.rstrip("/")
        self.backend_url = backend_url.rstrip("/")
        # token_client lets tests inject a transport; it talks to backend_url (not /public/v1).
        self._token_client = token_client
        self._open_browser = open_browser
        self._server_factory = server_factory

    def authorize_url(self, state: str) -> str:
        params = {"client_id": self.client_id, "response_type": "code", "state": state}
        return f"{self.frontend_url}/oauth/authorize?{urlencode(params)}"

    def run(self) -> OAuthResult:
        server = self._server_factory()
        try:
            self._open_browser(self.authorize_url(server.state))
            result = server.wait_for_callback()
        finally:
            server.close()

        if result.error:
            # Postiz/standard OAuth error codes (access_denied, etc.).
            raise PostizAuthError(f"OAuth bị từ chối hoặc lỗi: {result.error}")
        # CSRF: state on the callback must match what the server issued.
        if result.state != server.state:
            raise PostizAuthError("OAuth state không khớp (nghi ngờ CSRF). Hãy thử lại.")
        if not result.code:
            raise PostizAuthError("OAuth callback không có authorization code.")
        return self.exchange_code(result.code)

    def exchange_code(self, code: str) -> OAuthResult:
        client = self._token_client or _bare_client(self.backend_url)
        try:
            response = client.post(
                "/oauth/token",
                json={
                    "grant_type": "authorization_code",
                    "code": code,
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                },
                allow_retry=False,
            )
        except PostizError as exc:
            # OAuth token errors (invalid_grant/invalid_client) arrive as 4xx; the
            # client maps 400→PostizValidationError and 401/403→PostizAuthError.
            # For the OAuth flow these all mean "re-authorise", so normalise to auth.
            detail = getattr(exc, "message", str(exc))
            raise PostizAuthError(f"Đổi code lấy token thất bại: {detail}") from exc

        body = response.json_body or {}
        token = str(body.get("access_token") or "") if isinstance(body, dict) else ""
        if not token:
            raise PostizAuthError("Phản hồi token không có access_token.")
        return OAuthResult(
            access_token=token,
            organization_id=str(body.get("id") or ""),
            customer_id=str(body.get("cus") or ""),
        )


def _bare_client(backend_url: str) -> PostizHttpClient:
    """A client for the OAuth token endpoint (sits at backend root, no auth)."""
    from app.social_manager.auth import ApiKeyAuth

    return PostizHttpClient(backend_url, ApiKeyAuth(""), max_attempts=2)
