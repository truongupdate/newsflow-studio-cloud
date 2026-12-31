"""Property-based tests for the 7 correctness properties in the design.

All HTTP is mocked (no real network). Uses Hypothesis to assert invariants hold
across a wide range of inputs.
"""
from __future__ import annotations

from datetime import UTC, datetime, timezone

from hypothesis import given
from hypothesis import strategies as st

import app.core.http_retry as http_retry
from app.social_manager.auth import ApiKeyAuth, OAuth2Auth
from app.social_manager.client import (
    NON_RETRYABLE_STATUSES,
    PostizHttpClient,
    PostizResponse,
)
from app.social_manager.exceptions import PostizError
from app.social_manager.models import (
    CreatePostRequest,
    Integration,
    PostContentItem,
    PostItem,
    to_utc_iso,
)
from app.social_manager.posts import PostPayloadBuilder, PostTargetInput
from app.social_manager.settings_registry import PROVIDER_REGISTRY

RETRYABLE = sorted(http_retry.RETRYABLE_HTTP_STATUSES)
NON_RETRYABLE = sorted(NON_RETRYABLE_STATUSES)

# A reasonable datetime range with assorted tz offsets.
_DATETIMES = st.datetimes(
    min_value=datetime(2000, 1, 1),
    max_value=datetime(2100, 1, 1),
    timezones=st.sampled_from(
        [
            UTC,
            __import__("zoneinfo").ZoneInfo("Asia/Ho_Chi_Minh"),
            __import__("zoneinfo").ZoneInfo("America/New_York"),
        ]
    ),
)


class _SequenceTransport:
    """Always returns the same status; counts calls (for retry property)."""

    def __init__(self, status: int):
        self.status = status
        self.calls = 0

    def request(self, method, url, *, headers, timeout, json=None, data=None, files=None, params=None):
        self.calls += 1
        body = {"message": "err"} if status_is_error(self.status) else {"ok": True}
        return PostizResponse(self.status, body, "", {})


def status_is_error(status: int) -> bool:
    return not (200 <= status < 300)


# --- Property 5: UTC normalisation -------------------------------------------- #

@given(_DATETIMES)
def test_property_to_utc_iso_is_utc_and_roundtrips(dt):
    iso = to_utc_iso(dt)
    assert iso.endswith("Z")
    # Parse back: the represented instant equals the original instant.
    parsed = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    assert parsed == dt.astimezone(UTC).replace(microsecond=(dt.microsecond // 1000) * 1000)


# --- Property 2: Auth header verbatim, no Bearer ------------------------------ #

@given(st.text(min_size=1, max_size=60).filter(lambda s: s.strip()))
def test_property_auth_header_is_verbatim(token):
    for auth in (ApiKeyAuth(token), OAuth2Auth(token)):
        header = auth.auth_header()["Authorization"]
        assert header == token.strip()
        assert not header.lower().startswith("bearer ")


# --- Property 3: retry classification ----------------------------------------- #

@given(st.sampled_from(NON_RETRYABLE))
def test_property_non_retryable_status_not_retried(status):
    transport = _SequenceTransport(status)
    client = PostizHttpClient("https://api.postiz.com/public/v1", ApiKeyAuth("k"), transport=transport, max_attempts=4)
    try:
        client.get("/integrations")
    except PostizError:
        pass
    # 404 may be raised as generic error here (not DELETE) but must not retry.
    assert transport.calls == 1


@given(st.sampled_from(RETRYABLE), st.integers(min_value=2, max_value=5))
def test_property_retryable_status_retried_up_to_attempts(status, attempts):
    transport = _SequenceTransport(status)
    client = PostizHttpClient(
        "https://api.postiz.com/public/v1", ApiKeyAuth("k"), transport=transport, max_attempts=attempts
    )
    # Disable real sleeping via monkeypatch-free shim: backoff calls time.sleep,
    # which is fine but slow; cap attempts small and base low by patching sleep.
    original_sleep = http_retry.time.sleep
    http_retry.time.sleep = lambda _s: None
    try:
        try:
            client.get("/integrations")
        except PostizError:
            pass
    finally:
        http_retry.time.sleep = original_sleep
    assert transport.calls == attempts


# --- Property 1 & 7: payload build + round-trip ------------------------------- #

_TARGET_STRATEGY = st.sampled_from(
    [
        ("threads", {}),
        ("x", {"who_can_reply_post": "everyone"}),
        ("facebook", {}),
        ("instagram", {"post_type": "post"}),
        (
            "tiktok",
            {
                "privacy_level": "PUBLIC_TO_EVERYONE",
                "duet": True,
                "stitch": True,
                "comment": True,
                "autoAddMusic": "no",
                "brand_content_toggle": False,
                "brand_organic_toggle": False,
                "content_posting_method": "DIRECT_POST",
            },
        ),
        ("youtube", {"title": "A valid title", "type": "public"}),
    ]
)


@given(st.lists(_TARGET_STRATEGY, min_size=1, max_size=6), st.text(max_size=80))
def test_property_one_post_item_per_integration_with_matching_type(targets_raw, content):
    builder = PostPayloadBuilder()
    targets = [
        PostTargetInput(Integration(id=f"id-{i}", identifier=identifier), raw_settings=raw)
        for i, (identifier, raw) in enumerate(targets_raw)
    ]
    request = builder.build(targets=targets, content=content, post_type="now")

    # One posts[] entry per integration.
    assert len(request.posts) == len(targets)
    # settings.__type matches each integration identifier (Property 7 / R9.3).
    for target, item in zip(targets, request.posts, strict=True):
        assert item.settings["__type"] == target.integration.identifier


@given(st.lists(_TARGET_STRATEGY, min_size=1, max_size=4))
def test_property_create_post_request_round_trip(targets_raw):
    posts = []
    for i, (identifier, raw) in enumerate(targets_raw):
        settings = PROVIDER_REGISTRY.build(identifier, raw)
        posts.append(
            PostItem(
                integration={"id": f"id-{i}"},
                value=[PostContentItem(content="x", image=[])],
                settings=settings.to_payload(),
            )
        )
    req = CreatePostRequest(type="now", date=datetime(2024, 1, 1, tzinfo=UTC), posts=posts)
    reparsed = CreatePostRequest.model_validate(req.model_dump(mode="python"))
    assert len(reparsed.posts) == len(req.posts)
    assert [p.settings for p in reparsed.posts] == [p.settings for p in req.posts]
