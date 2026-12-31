from __future__ import annotations

from datetime import UTC, datetime, timezone
from zoneinfo import ZoneInfo

from app.social_manager.exceptions import (
    PostizAuthError,
    PostizError,
    PostizRateLimitError,
    PostizValidationError,
)
from app.social_manager.models import (
    CreatePostRequest,
    Integration,
    MediaFile,
    PostContentItem,
    PostItem,
    map_post_state,
    to_utc_iso,
)


def test_to_utc_iso_converts_tz_aware_to_utc_z():
    dt = datetime(2024, 12, 14, 17, 0, 0, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))  # +07:00
    assert to_utc_iso(dt) == "2024-12-14T10:00:00.000Z"


def test_to_utc_iso_treats_naive_as_utc():
    dt = datetime(2024, 12, 14, 10, 0, 0)
    assert to_utc_iso(dt) == "2024-12-14T10:00:00.000Z"


def test_create_post_request_serialises_date_as_utc_iso():
    req = CreatePostRequest(
        type="schedule",
        date=datetime(2024, 12, 14, 17, 0, 0, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh")),
        posts=[
            PostItem(
                integration={"id": "int-1"},
                value=[PostContentItem(content="hi", image=[])],
                settings={"__type": "threads"},
            )
        ],
    )
    payload = req.to_payload()
    assert payload["date"] == "2024-12-14T10:00:00.000Z"
    assert payload["type"] == "schedule"
    assert payload["posts"][0]["settings"]["__type"] == "threads"
    # Optional None fields are dropped.
    assert "order" not in payload
    assert "inter" not in payload


def test_create_post_request_round_trip():
    req = CreatePostRequest(
        type="now",
        date=datetime(2024, 1, 1, 0, 0, 0, tzinfo=UTC),
        posts=[
            PostItem(
                integration={"id": "int-1"},
                value=[PostContentItem(content="hello", image=[])],
                settings={"__type": "x", "who_can_reply_post": "everyone"},
            )
        ],
    )
    reparsed = CreatePostRequest.model_validate(req.model_dump(mode="python"))
    assert reparsed.type == req.type
    assert reparsed.posts[0].settings == req.posts[0].settings


def test_integration_target_and_selectable_flags():
    enabled = Integration(id="1", identifier="tiktok", disabled=False)
    disabled = Integration(id="2", identifier="facebook", disabled=True)
    other = Integration(id="3", identifier="linkedin")

    assert enabled.is_target_platform and enabled.selectable
    assert disabled.is_target_platform and not disabled.selectable
    assert not other.is_target_platform


def test_media_file_as_ref_keeps_id_and_path():
    media = MediaFile(id="m1", path="https://uploads.postiz.com/a.png", name="a.png")
    ref = media.as_ref()
    assert ref.id == "m1"
    assert ref.path == "https://uploads.postiz.com/a.png"


def test_map_post_state():
    assert map_post_state("DRAFT") == "Draft"
    assert map_post_state("QUEUE") == "Scheduled"
    assert map_post_state("PUBLISHED") == "Published"
    assert map_post_state("ERROR") == "Failed"
    assert map_post_state(None) == "Pending"
    assert map_post_state("unknown") == "Pending"


def test_exception_hierarchy_and_fields():
    assert issubclass(PostizAuthError, PostizError)
    assert issubclass(PostizRateLimitError, PostizError)
    assert issubclass(PostizValidationError, PostizError)

    rate = PostizRateLimitError("slow down", retry_after=30.0, endpoint="/posts")
    assert rate.retry_after == 30.0
    assert "HTTP 429" in str(rate)

    val = PostizValidationError("missing field", status=400, field="title")
    assert val.field == "title"
