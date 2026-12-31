from __future__ import annotations

from datetime import UTC, datetime, timezone

from app.social_manager.auth import ApiKeyAuth
from app.social_manager.client import PostizHttpClient, PostizResponse
from app.social_manager.models import Integration, MediaRef
from app.social_manager.posts import PostPayloadBuilder, PostsService, PostTargetInput
from app.social_manager.queue_store import PostQueueStore


class FakeTransport:
    def __init__(self, responses: dict[str, PostizResponse]):
        self.responses = responses
        self.calls: list[dict] = []

    def request(self, method, url, *, headers, timeout, json=None, data=None, files=None, params=None):
        self.calls.append({"method": method, "url": url, "json": json, "params": params})
        for key, resp in self.responses.items():
            m, _, frag = key.partition(" ")
            if method == m and frag in url:
                return resp
        return PostizResponse(404, {"message": "no stub"}, "", {})


def _service(responses, queue_store=None):
    transport = FakeTransport(responses)
    client = PostizHttpClient("https://api.postiz.com/public/v1", ApiKeyAuth("k"), transport=transport)
    return PostsService(client, queue_store=queue_store), transport


def _integration(identifier: str, _id: str) -> Integration:
    return Integration(id=_id, name=identifier, identifier=identifier)


def test_builder_creates_one_post_item_per_integration_with_correct_type():
    builder = PostPayloadBuilder()
    targets = [
        PostTargetInput(_integration("threads", "t1")),
        PostTargetInput(
            _integration("x", "x1"),
            raw_settings={"who_can_reply_post": "everyone"},
        ),
    ]
    request = builder.build(targets=targets, content="hello", post_type="now")
    payload = request.to_payload()

    assert len(payload["posts"]) == 2
    types = {p["settings"]["__type"] for p in payload["posts"]}
    assert types == {"threads", "x"}
    # Each post item carries the shared content.
    assert all(p["value"][0]["content"] == "hello" for p in payload["posts"])


def test_builder_attaches_shared_media():
    builder = PostPayloadBuilder()
    media = [MediaRef(id="m1", path="https://uploads.postiz.com/a.png")]
    request = builder.build(
        targets=[PostTargetInput(_integration("instagram", "i1"), raw_settings={"post_type": "post"})],
        content="pic",
        media=media,
    )
    payload = request.to_payload()
    assert payload["posts"][0]["value"][0]["image"][0]["id"] == "m1"


def test_create_sends_single_request_for_multiple_integrations():
    service, transport = _service(
        {"POST /posts": PostizResponse(200, [{"postId": "p1", "integration": "t1"}, {"postId": "p2", "integration": "x1"}], "", {})}
    )
    builder = PostPayloadBuilder()
    request = builder.build(
        targets=[
            PostTargetInput(_integration("threads", "t1")),
            PostTargetInput(_integration("x", "x1"), raw_settings={"who_can_reply_post": "everyone"}),
        ],
        content="hi",
    )
    results = service.create(request)

    # Exactly one POST /posts call carried both integrations.
    post_calls = [c for c in transport.calls if c["method"] == "POST"]
    assert len(post_calls) == 1
    assert len(post_calls[0]["json"]["posts"]) == 2
    assert {r.postId for r in results} == {"p1", "p2"}


def test_create_records_queue_items(tmp_path):
    store = PostQueueStore(tmp_path / "q.sqlite")
    service, _ = _service(
        {"POST /posts": PostizResponse(200, [{"postId": "p1", "integration": "t1"}], "", {})},
        queue_store=store,
    )
    builder = PostPayloadBuilder()
    request = builder.build(
        targets=[PostTargetInput(_integration("threads", "t1"))],
        content="queued content",
        post_type="schedule",
        date=datetime(2024, 12, 14, 10, 0, tzinfo=UTC),
    )
    service.create(request)

    items = store.list()
    assert len(items) == 1
    assert items[0].post_id == "p1"
    assert items[0].local_state == "Scheduled"
    assert items[0].content == "queued content"


def test_list_maps_states_and_syncs_queue(tmp_path):
    store = PostQueueStore(tmp_path / "q.sqlite")
    body = {
        "posts": [
            {"id": "a", "content": "x", "state": "PUBLISHED", "releaseURL": "https://x/1",
             "integration": {"id": "i1", "providerIdentifier": "x"}},
            {"id": "b", "content": "y", "state": "ERROR",
             "integration": {"id": "i2", "providerIdentifier": "tiktok"}},
        ]
    }
    service, _ = _service({"GET /posts": PostizResponse(200, body, "", {})}, queue_store=store)
    posts = service.list(datetime(2024, 12, 1, tzinfo=UTC), datetime(2024, 12, 31, tzinfo=UTC))

    assert {p.id for p in posts} == {"a", "b"}
    states = {item.post_id: item.local_state for item in store.list()}
    assert states["a"] == "Published"
    assert states["b"] == "Failed"


def test_list_sends_utc_iso_date_params():
    service, transport = _service({"GET /posts": PostizResponse(200, {"posts": []}, "", {})})
    service.list(datetime(2024, 12, 1, tzinfo=UTC), datetime(2024, 12, 31, 23, 59, tzinfo=UTC))
    params = transport.calls[0]["params"]
    assert params["startDate"].endswith("Z")
    assert params["endDate"].endswith("Z")


def test_delete_removes_from_queue(tmp_path):
    store = PostQueueStore(tmp_path / "q.sqlite")
    from app.social_manager.models import QueueItem

    store.upsert(QueueItem(post_id="p1", platform="x"))
    service, transport = _service({"DELETE /posts/": PostizResponse(200, {"id": "p1"}, "", {})}, queue_store=store)

    returned = service.delete("p1")
    assert returned == "p1"
    assert store.list() == []


def test_change_status_calls_put():
    service, transport = _service({"PUT /posts/": PostizResponse(200, {"id": "p1", "state": "QUEUE"}, "", {})})
    result = service.change_status("p1", "schedule")
    assert result["state"] == "QUEUE"
    assert transport.calls[0]["method"] == "PUT"
    assert transport.calls[0]["json"] == {"status": "schedule"}
