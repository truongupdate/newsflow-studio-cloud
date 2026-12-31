from __future__ import annotations

import os
import secrets
import time
import urllib.parse
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer

from app.config.secrets import get_env_secret


@dataclass(slots=True)
class OAuthCallbackResult:
    code: str = ""
    error: str = ""
    state: str = ""
    redirect_uri: str = ""


class LocalOAuthCallbackServer:
    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        path: str = "/callback",
        timeout: int = 600,
        bind_warning: str = "",
    ):
        self.state = secrets.token_urlsafe(24)
        self.path = path if path.startswith("/") else f"/{path}"
        self.bind_warning = bind_warning
        self._server = _CallbackHTTPServer(
            (host, port), _CallbackHandler, expected_state=self.state, expected_path=self.path
        )
        self._server.timeout = timeout

    @property
    def redirect_uri(self) -> str:
        host, port = self._server.server_address
        return f"http://{host}:{port}{self.path}"

    def wait_for_callback(self) -> OAuthCallbackResult:
        deadline = time.monotonic() + max(1, int(self._server.timeout or 600))
        while not self._server.done:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                suffix = f" {self.bind_warning}" if self.bind_warning else ""
                self._server.error = (
                    "Khong nhan duoc OAuth callback tai "
                    f"{self.redirect_uri}. Neu trinh duyet bao ERR_CONNECTION_REFUSED, hay bam Dang nhap lai "
                    "de mo lai local callback server, kiem tra port SOCIAL_OAUTH_PORT va redirect URI trong developer console."
                    f"{suffix}"
                )
                break
            self._server.timeout = min(remaining, 2.0)
            self._server.handle_request()
        return OAuthCallbackResult(
            code=self._server.code,
            error=self._server.error,
            state=self._server.received_state,
            redirect_uri=self.redirect_uri,
        )

    def close(self) -> None:
        self._server.server_close()


def create_local_oauth_server(*, path: str = "/callback", timeout: int = 600) -> LocalOAuthCallbackServer:
    raw_port = get_env_secret("SOCIAL_OAUTH_PORT", os.environ.get("SOCIAL_OAUTH_PORT", "8765")).strip()
    raw_timeout = get_env_secret("SOCIAL_OAUTH_TIMEOUT", os.environ.get("SOCIAL_OAUTH_TIMEOUT", str(timeout))).strip()
    try:
        port = int(raw_port)
    except ValueError:
        port = 8765
    try:
        resolved_timeout = max(30, int(raw_timeout))
    except ValueError:
        resolved_timeout = timeout
    try:
        return LocalOAuthCallbackServer(port=port, path=path, timeout=resolved_timeout)
    except OSError as exc:
        if port == 0:
            raise RuntimeError(f"Khong mo duoc local OAuth callback server: {exc}") from exc
        warning = (
            f"Port OAuth {port} khong kha dung nen app dung port tam thoi. "
            "Neu nen tang bao redirect_uri khong hop le, hay giai phong port nay hoac doi SOCIAL_OAUTH_PORT "
            "va them redirect URI moi trong developer console."
        )
        return LocalOAuthCallbackServer(port=0, path=path, timeout=resolved_timeout, bind_warning=warning)


class _CallbackHTTPServer(HTTPServer):
    allow_reuse_address = True

    def __init__(self, server_address, RequestHandlerClass, *, expected_state: str, expected_path: str):
        super().__init__(server_address, RequestHandlerClass)
        self.expected_state = expected_state
        self.expected_path = expected_path
        self.received_state = ""
        self.code = ""
        self.error = ""
        self.done = False


class _CallbackHandler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - stdlib API
        parsed = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed.query)
        self.server.received_state = params.get("state", [""])[0]
        if parsed.path != self.server.expected_path:
            self._send_html(
                404,
                "OAuth callback path khong hop le",
                f"Duong dan nhan duoc: {parsed.path}. Hay quay lai cua so dang nhap OAuth.",
            )
            return
        has_oauth_payload = any(name in params for name in ("code", "error", "error_description", "state"))
        if not has_oauth_payload:
            self._send_html(
                200,
                "OAuth callback server dang san sang",
                "Tab nay khong co ma dang nhap. Hay quay lai tab Google OAuth vua duoc phan mem mo, khong can refresh trang nay.",
            )
            return
        elif self.server.received_state != self.server.expected_state:
            self.server.error = "OAuth state khong khop. Hay thu dang nhap lai."
            self.server.done = True
            self._send_html(400, "OAuth state khong khop", "Hay dong tab nay va dang nhap lai tu phan mem.")
            return
        else:
            self.server.code = params.get("code", [""])[0]
            self.server.error = params.get("error_description", [""])[0] or params.get("error", [""])[0]
            if not self.server.code and not self.server.error:
                self.server.error = "OAuth callback khong co authorization code."
            self.server.done = True
        self._send_html(
            200,
            "Da nhan phan hoi dang nhap",
            "Ban co the dong tab nay va quay lai phan mem.",
        )

    def _send_html(self, status: int, title: str, message: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        body = f"<html><body style='font-family:Arial,sans-serif'><h3>{title}</h3><p>{message}</p></body></html>"
        self.wfile.write(body.encode("utf-8"))

    def log_message(self, format, *args):  # noqa: A002,N802 - stdlib API
        return
