from __future__ import annotations

import socket
import threading
import urllib.parse
import urllib.request
from http.client import HTTPConnection

from app.core.accounts.oauth_server import LocalOAuthCallbackServer, create_local_oauth_server


def _wait_in_thread(server: LocalOAuthCallbackServer):
    holder = {}

    def run() -> None:
        holder["result"] = server.wait_for_callback()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return holder, thread


def test_local_oauth_callback_server_receives_code():
    server = LocalOAuthCallbackServer(port=0, timeout=5)
    try:
        holder, thread = _wait_in_thread(server)
        url = f"{server.redirect_uri}?code=abc123&state={urllib.parse.quote(server.state)}"

        with urllib.request.urlopen(url, timeout=5) as response:
            assert response.status == 200

        thread.join(5)
        assert not thread.is_alive()
        result = holder["result"]
        assert result.code == "abc123"
        assert result.error == ""
        assert result.state == server.state
        assert result.redirect_uri == server.redirect_uri
    finally:
        server.close()


def test_local_oauth_callback_server_ignores_unrelated_request():
    server = LocalOAuthCallbackServer(port=0, timeout=5)
    try:
        holder, thread = _wait_in_thread(server)
        host, port = (
            urllib.parse.urlparse(server.redirect_uri).hostname,
            urllib.parse.urlparse(server.redirect_uri).port,
        )

        conn = HTTPConnection(host, port, timeout=5)
        conn.request("GET", "/favicon.ico")
        response = conn.getresponse()
        assert response.status == 404
        response.read()
        conn.close()

        url = f"{server.redirect_uri}?code=real-code&state={urllib.parse.quote(server.state)}"
        with urllib.request.urlopen(url, timeout=5) as response:
            assert response.status == 200

        thread.join(5)
        assert not thread.is_alive()
        result = holder["result"]
        assert result.code == "real-code"
        assert result.error == ""
    finally:
        server.close()


def test_local_oauth_callback_server_ignores_empty_callback_page():
    server = LocalOAuthCallbackServer(port=0, timeout=5)
    try:
        holder, thread = _wait_in_thread(server)

        with urllib.request.urlopen(server.redirect_uri, timeout=5) as response:
            assert response.status == 200

        url = f"{server.redirect_uri}?code=after-empty&state={urllib.parse.quote(server.state)}"
        with urllib.request.urlopen(url, timeout=5) as response:
            assert response.status == 200

        thread.join(5)
        assert not thread.is_alive()
        result = holder["result"]
        assert result.code == "after-empty"
        assert result.error == ""
    finally:
        server.close()


def test_create_local_oauth_server_falls_back_when_configured_port_is_busy(monkeypatch):
    busy = socket.socket()
    busy.bind(("127.0.0.1", 0))
    busy.listen(1)
    busy_port = busy.getsockname()[1]
    monkeypatch.setenv("SOCIAL_OAUTH_PORT", str(busy_port))

    try:
        server = create_local_oauth_server(timeout=5)
        try:
            actual_port = urllib.parse.urlparse(server.redirect_uri).port
            assert actual_port != busy_port
            assert server.bind_warning
        finally:
            server.close()
    finally:
        busy.close()
