from __future__ import annotations

import logging

import pytest

import app.core.http_retry as http_retry
from app.social_manager.auth import ApiKeyAuth
from app.social_manager.client import (
    ApiCallLog,
    PostizHttpClient,
    PostizResponse,
    RequestsTransport,
)
from app.social_manager.exceptions import (
    PostizAuthError,
    PostizRateLimitError,
    PostizServerError,
    PostizValidationError,
)


class FakeTransport:
    """Returns queued PostizResponses; records the requests it received."""

    def __init__(self, responses: list[PostizResponse]):
        self._responses = list(responses)
        self.calls: list[dict] = []

    def request(self, method, url, *, headers, timeout, json=None, data=None, files=None, params=None):
        self.calls.append(
            {"method": method, "url": url, "headers": headers, "json": json, "params": params, "files": files}
        )
        if len(self._responses) == 1:
            return self._responses[0]
        return self._responses.pop(0)


def _resp(status, body=None, headers=None, text=""):
    return PostizResponse(status_code=status, json_body=body, text=text, headers=headers or {})


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(http_retry.time, "sleep", lambda _s: None)


def _client(transport):
    return PostizHttpClient("https://api.postiz.com/public/v1", ApiKeyAuth("secret-key"), transport=transport)


def test_auth_header_sent_verbatim_without_bearer():
    transport = FakeTransport([_resp(200, {"connected": True})])
    _client(transport).get("/is-connected")
    assert transport.calls[0]["headers"]["Authorization"] == "secret-key"
    assert "Bearer" not in transport.calls[0]["headers"]["Authorization"]


def test_base_url_joined_with_path():
    transport = FakeTransport([_resp(200, [])])
    _client(transport).get("/integrations")
    assert transport.calls[0]["url"] == "https://api.postiz.com/public/v1/integrations"


def test_retries_500_then_succeeds():
    transport = FakeTransport([_resp(500, {"error": "server"}, text="server"), _resp(200, {"ok": True})])
    resp = _client(transport).get("/integrations")
    assert resp.status_code == 200
    assert len(transport.calls) == 2


def test_retries_429_respecting_retry_after(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr(http_retry.time, "sleep", slept.append)
    transport = FakeTransport(
        [_resp(429, {"error": "rate"}, headers={"Retry-After": "30"}), _resp(200, {"ok": True})]
    )
    resp = _client(transport).get("/posts")
    assert resp.status_code == 200
    assert slept == [30.0]


def test_does_not_retry_401():
    transport = FakeTransport([_resp(401, {"message": "API key không hợp lệ"})])
    with pytest.raises(PostizAuthError):
        _client(transport).get("/integrations")
    assert len(transport.calls) == 1


def test_does_not_retry_400_validation():
    transport = FakeTransport([_resp(400, {"message": "bad payload"})])
    with pytest.raises(PostizValidationError):
        _client(transport).post("/posts", json={})
    assert len(transport.calls) == 1


def test_500_eventually_raises_server_error():
    transport = FakeTransport([_resp(500, {"error": "server"}, text="boom")])
    with pytest.raises(PostizServerError):
        _client(transport).get("/integrations")
    # Retried up to max_attempts (default 4).
    assert len(transport.calls) == 4


def test_429_after_exhaustion_raises_rate_limit():
    transport = FakeTransport([_resp(429, {"error": "rate"}, headers={"Retry-After": "1"})])
    with pytest.raises(PostizRateLimitError) as excinfo:
        _client(transport).get("/posts")
    assert excinfo.value.retry_after == 1.0


def test_delete_404_is_idempotent_success():
    transport = FakeTransport([_resp(404, {"message": "not found"})])
    resp = _client(transport).delete("/posts/abc")
    assert resp.status_code == 404  # not raised
    assert len(transport.calls) == 1


def test_post_posts_does_not_auto_retry_on_result_when_disabled():
    # allow_retry=False → a 500 result is surfaced (not retried at the result level).
    transport = FakeTransport([_resp(500, {"error": "server"}, text="x")])
    with pytest.raises(PostizServerError):
        _client(transport).post("/posts", json={"x": 1}, allow_retry=False)
    assert len(transport.calls) == 1


def test_log_sink_receives_record_without_raw_token(caplog):
    records: list[ApiCallLog] = []
    transport = FakeTransport([_resp(200, {"connected": True})])
    client = PostizHttpClient(
        "https://api.postiz.com/public/v1",
        ApiKeyAuth("super-secret-token-value"),
        transport=transport,
        on_log=records.append,
    )
    with caplog.at_level(logging.DEBUG, logger="app.social_manager.client"):
        client.get("/is-connected")
    assert records and records[0].status == 200
    assert records[0].category == "ok"
    # The raw token must never appear in logs.
    assert "super-secret-token-value" not in caplog.text


def test_requests_transport_is_a_valid_transport():
    # Structural check: RequestsTransport satisfies the protocol surface.
    assert hasattr(RequestsTransport(), "request")
