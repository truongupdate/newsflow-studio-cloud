from __future__ import annotations

import pytest

from app.social_manager.auth import ApiKeyAuth
from app.social_manager.client import PostizHttpClient, PostizResponse
from app.social_manager.exceptions import PostizValidationError
from app.social_manager.integrations import IntegrationsService


class FakeTransport:
    def __init__(self, responses: dict[str, PostizResponse]):
        # key = "METHOD path-substring"
        self.responses = responses
        self.calls: list[dict] = []

    def request(self, method, url, *, headers, timeout, json=None, data=None, files=None, params=None):
        self.calls.append({"method": method, "url": url, "params": params})
        for key, resp in self.responses.items():
            m, _, frag = key.partition(" ")
            if method == m and frag in url:
                return resp
        return PostizResponse(status_code=404, json_body={"message": "no stub"}, text="", headers={})


def _service(responses):
    transport = FakeTransport(responses)
    client = PostizHttpClient("https://api.postiz.com/public/v1", ApiKeyAuth("k"), transport=transport)
    return IntegrationsService(client), transport


def test_is_connected_true():
    service, _ = _service({"GET /is-connected": PostizResponse(200, {"connected": True}, "", {})})
    assert service.is_connected() is True


def test_is_connected_false_when_missing_field():
    service, _ = _service({"GET /is-connected": PostizResponse(200, {}, "", {})})
    assert service.is_connected() is False


def test_list_parses_integrations():
    body = [
        {"id": "1", "name": "Nevo", "identifier": "x", "picture": "p", "disabled": False, "profile": "nevo"},
        {"id": "2", "name": "Page", "identifier": "facebook", "disabled": True},
    ]
    service, _ = _service({"GET /integrations": PostizResponse(200, body, "", {})})
    result = service.list()
    assert [i.id for i in result] == ["1", "2"]
    assert result[1].disabled is True
    assert result[1].selectable is False
    assert result[0].is_target_platform is True


def test_list_target_first_orders_target_platforms_before_others():
    body = [
        {"id": "1", "name": "LinkedIn", "identifier": "linkedin"},
        {"id": "2", "name": "Aaa TikTok", "identifier": "tiktok"},
    ]
    service, _ = _service({"GET /integrations": PostizResponse(200, body, "", {})})
    ordered = service.list_target_first()
    assert ordered[0].identifier == "tiktok"
    assert ordered[1].identifier == "linkedin"


def test_connect_url_returns_url():
    service, transport = _service(
        {"GET /social/x": PostizResponse(200, {"url": "https://twitter.com/oauth"}, "", {})}
    )
    url = service.connect_url("x")
    assert url == "https://twitter.com/oauth"


def test_connect_url_passes_refresh_param():
    service, transport = _service(
        {"GET /social/youtube": PostizResponse(200, {"url": "https://g/oauth"}, "", {})}
    )
    service.connect_url("youtube", refresh="int-9")
    assert transport.calls[0]["params"] == {"refresh": "int-9"}


def test_connect_url_400_external_url_guides_to_dashboard():
    service, _ = _service(
        {"GET /social/mastodon": PostizResponse(400, {"message": "needs external url"}, "", {})}
    )
    with pytest.raises(PostizValidationError) as excinfo:
        service.connect_url("mastodon")
    assert "dashboard" in str(excinfo.value).lower()


def test_delete_integration_calls_endpoint():
    service, transport = _service({"DELETE /integrations/": PostizResponse(200, {"id": "x"}, "", {})})
    service.delete("int-1")
    assert transport.calls[0]["method"] == "DELETE"
    assert "/integrations/int-1" in transport.calls[0]["url"]
