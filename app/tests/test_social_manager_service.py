from __future__ import annotations

import pytest

from app.social_manager.auth import PostizCredentials, PostizCredentialStore
from app.social_manager.client import PostizResponse
from app.social_manager.exceptions import PostizAuthError
from app.social_manager.queue_store import PostQueueStore
from app.social_manager.service import SocialManagerService, build_service


class FakeTransport:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def request(self, method, url, *, headers, timeout, json=None, data=None, files=None, params=None):
        self.calls.append({"method": method, "url": url, "headers": headers})
        for key, resp in self.responses.items():
            m, _, frag = key.partition(" ")
            if method == m and frag in url:
                return resp
        return PostizResponse(404, {"message": "no stub"}, "", {})


def test_service_wires_subservices_and_uses_credentials(tmp_path):
    transport = FakeTransport({"GET /is-connected": PostizResponse(200, {"connected": True}, "", {})})
    creds = PostizCredentials(api_key="my-key", base_url="https://api.postiz.com/public/v1")
    service = SocialManagerService(creds, transport=transport, queue_store=PostQueueStore(tmp_path / "q.sqlite"))

    assert service.is_connected() is True
    # Auth header carried the api key verbatim.
    assert transport.calls[0]["headers"]["Authorization"] == "my-key"
    # All sub-services share the one client.
    assert service.integrations.client is service.client
    assert service.media.client is service.client
    assert service.posts.client is service.client


def test_build_service_requires_credentials(tmp_path):
    env_file = tmp_path / ".env"
    store = PostizCredentialStore(env_path=env_file)  # empty
    with pytest.raises(PostizAuthError):
        build_service(store=store)


def test_build_service_from_stored_api_key(tmp_path):
    env_file = tmp_path / ".env"
    store = PostizCredentialStore(env_path=env_file)
    store.save_api_key("stored-key")
    transport = FakeTransport({"GET /is-connected": PostizResponse(200, {"connected": True}, "", {})})

    service = build_service(store=store, transport=transport, queue_store=PostQueueStore(tmp_path / "q.sqlite"))
    assert service.is_connected() is True
