"""Pydantic v2 models for the Postiz Public API.

All request/response shapes are modelled after the verified Postiz docs
(https://docs.postiz.com/public-api). The ``__type`` discriminated settings live
in ``settings_registry`` to keep this module free of per-platform branching.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

PostType = Literal["now", "schedule", "draft"]
PostState = Literal["QUEUE", "PUBLISHED", "ERROR", "DRAFT"]

# Target platforms highlighted in the UI (still lists every integration Postiz returns).
TARGET_PLATFORMS: tuple[str, ...] = (
    "facebook",
    "instagram",
    "instagram-standalone",
    "tiktok",
    "youtube",
    "threads",
    "x",
)


def _to_utc(value: datetime) -> datetime:
    """Normalise any datetime to a timezone-aware UTC datetime."""
    if value.tzinfo is None:
        # Treat naive datetimes as UTC rather than guessing local time.
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def to_utc_iso(value: datetime) -> str:
    """Serialise a datetime to Postiz's expected UTC ISO-8601 form (``...Z``)."""
    dt = _to_utc(value)
    # Millisecond precision with a trailing Z, matching the docs examples.
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


class Customer(BaseModel):
    id: str
    name: str | None = None


class Integration(BaseModel):
    """A connected social channel (Postiz "integration")."""

    id: str
    name: str = ""
    identifier: str = ""
    picture: str | None = None
    disabled: bool = False
    profile: str | None = None
    customer: Customer | None = None

    @property
    def is_target_platform(self) -> bool:
        return self.identifier in TARGET_PLATFORMS

    @property
    def selectable(self) -> bool:
        """Disabled channels cannot be chosen as a post target."""
        return not self.disabled


class MediaFile(BaseModel):
    """Response of ``POST /upload`` and ``POST /upload-from-url``."""

    id: str
    path: str
    name: str | None = None
    organizationId: str | None = None
    createdAt: datetime | None = None
    updatedAt: datetime | None = None

    def as_ref(self) -> MediaRef:
        return MediaRef(id=self.id, path=self.path)


class MediaRef(BaseModel):
    """The ``{id, path}`` pair embedded in a post's ``image`` array."""

    id: str
    path: str


class TagItem(BaseModel):
    value: str
    label: str


class PostContentItem(BaseModel):
    """One entry in ``value[]`` (multiple entries = a thread)."""

    content: str
    image: list[MediaRef] = Field(default_factory=list)
    id: str | None = None


class PostItem(BaseModel):
    """One platform target within a create-post request."""

    integration: dict[str, str]
    value: list[PostContentItem]
    settings: dict[str, Any]
    group: str | None = None


class CreatePostRequest(BaseModel):
    """Body of ``POST /posts``."""

    type: PostType
    date: datetime
    shortLink: bool = False
    tags: list[TagItem] = Field(default_factory=list)
    posts: list[PostItem] = Field(default_factory=list)
    order: str | None = None
    inter: float | None = None

    @field_validator("date")
    @classmethod
    def _normalise_date(cls, value: datetime) -> datetime:
        return _to_utc(value)

    @field_serializer("date")
    def _serialize_date(self, value: datetime) -> str:
        return to_utc_iso(value)

    def to_payload(self) -> dict[str, Any]:
        """JSON-ready dict for the API (drops ``None`` optionals)."""
        return self.model_dump(mode="json", exclude_none=True)


class CreatePostResult(BaseModel):
    """One element of the ``POST /posts`` 200 response."""

    postId: str
    integration: str


class PostIntegrationRef(BaseModel):
    id: str | None = None
    providerIdentifier: str | None = None
    name: str | None = None
    picture: str | None = None


class Post(BaseModel):
    """An element returned by ``GET /posts``."""

    id: str
    content: str | None = None
    publishDate: datetime | None = None
    releaseURL: str | None = None
    state: PostState | None = None
    integration: PostIntegrationRef | None = None


class ConnectionStatus(BaseModel):
    connected: bool = False


class SlotResponse(BaseModel):
    date: datetime


# Local queue states (how the desktop app presents a post's lifecycle).
LocalQueueState = Literal["Pending", "Scheduled", "Published", "Failed", "Draft"]

# Postiz post state -> local queue state.
STATE_MAP: dict[str, LocalQueueState] = {
    "DRAFT": "Draft",
    "QUEUE": "Scheduled",
    "PUBLISHED": "Published",
    "ERROR": "Failed",
}


def map_post_state(state: str | None) -> LocalQueueState:
    return STATE_MAP.get(str(state or "").upper(), "Pending")


class QueueItem(BaseModel):
    """A locally-tracked post in the desktop queue."""

    model_config = ConfigDict(populate_by_name=True)

    post_id: str
    integration_id: str = ""
    platform: str = ""
    content: str = ""
    publish_date: datetime | None = None
    local_state: LocalQueueState = "Pending"
    release_url: str | None = None
