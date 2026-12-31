"""Per-platform post settings, keyed by Postiz ``__type``.

Each platform is a small Pydantic model registered in ``PROVIDER_REGISTRY``.
Adding a new platform = define a model + one ``register`` call; the rest of the
codebase never branches on platform (Open/Closed). Schemas mirror the verified
Postiz provider docs.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.social_manager.exceptions import PostizValidationError
from app.social_manager.models import MediaRef, TagItem


class ProviderSettings(BaseModel):
    """Base for all platform settings; ``__type`` identifies the platform."""

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    type_: str = Field(alias="__type")

    def to_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


class Collaborator(BaseModel):
    label: str


class XSettings(ProviderSettings):
    type_: Literal["x"] = Field(default="x", alias="__type")
    who_can_reply_post: Literal[
        "everyone", "following", "mentionedUsers", "subscribers", "verified"
    ] = "everyone"
    community: str = ""
    made_with_ai: bool = False
    paid_partnership: bool = False


class FacebookSettings(ProviderSettings):
    type_: Literal["facebook"] = Field(default="facebook", alias="__type")
    url: str | None = None


class InstagramSettings(ProviderSettings):
    type_: Literal["instagram", "instagram-standalone"] = Field(default="instagram", alias="__type")
    post_type: Literal["post", "story"]
    is_trial_reel: bool = False
    graduation_strategy: Literal["MANUAL", "SS_PERFORMANCE"] | None = None
    collaborators: list[Collaborator] = Field(default_factory=list)


class TikTokSettings(ProviderSettings):
    type_: Literal["tiktok"] = Field(default="tiktok", alias="__type")
    title: str = Field(default="", max_length=90)
    privacy_level: Literal[
        "PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR", "SELF_ONLY"
    ]
    duet: bool
    stitch: bool
    comment: bool
    autoAddMusic: Literal["yes", "no"] = "no"
    brand_content_toggle: bool = False
    brand_organic_toggle: bool = False
    video_made_with_ai: bool = False
    content_posting_method: Literal["DIRECT_POST", "UPLOAD"] = "DIRECT_POST"


class YouTubeSettings(ProviderSettings):
    type_: Literal["youtube"] = Field(default="youtube", alias="__type")
    title: str = Field(min_length=2, max_length=100)
    type: Literal["public", "unlisted", "private"] = "public"
    selfDeclaredMadeForKids: Literal["yes", "no"] = "no"
    thumbnail: MediaRef | None = None
    tags: list[TagItem] = Field(default_factory=list)


class ThreadsSettings(ProviderSettings):
    type_: Literal["threads"] = Field(default="threads", alias="__type")


class EmptySettings(ProviderSettings):
    """For platforms that only need ``__type`` (mastodon, bluesky, telegram, ...)."""


class ProviderSettingsRegistry:
    """Maps a Postiz ``identifier``/``__type`` to a settings model."""

    def __init__(self) -> None:
        self._by_type: dict[str, type[ProviderSettings]] = {}

    def register(self, type_name: str, model: type[ProviderSettings]) -> None:
        self._by_type[type_name] = model

    def is_registered(self, identifier: str) -> bool:
        return identifier in self._by_type

    def model_for(self, identifier: str) -> type[ProviderSettings]:
        return self._by_type.get(identifier, EmptySettings)

    def required_fields(self, identifier: str) -> list[str]:
        model = self.model_for(identifier)
        return [
            name
            for name, field in model.model_fields.items()
            if field.is_required() and field.alias != "__type" and name != "type_"
        ]

    def build(self, identifier: str, raw: dict[str, Any] | None = None) -> ProviderSettings:
        """Validate and build settings for ``identifier``.

        Always injects the correct ``__type`` from the integration's identifier
        so the caller can never mismatch platform and settings (R9.3).
        """
        data = dict(raw or {})
        data["__type"] = identifier
        model = self.model_for(identifier)
        try:
            return model.model_validate(data)
        except ValidationError as exc:
            missing = _first_missing_field(exc)
            raise PostizValidationError(
                f"Thiếu/sai trường settings cho '{identifier}': {missing or exc.errors()}",
                field=missing,
            ) from exc


def _first_missing_field(exc: ValidationError) -> str | None:
    for error in exc.errors():
        loc = error.get("loc") or ()
        if loc:
            return str(loc[-1])
    return None


def _build_default_registry() -> ProviderSettingsRegistry:
    registry = ProviderSettingsRegistry()
    registry.register("x", XSettings)
    registry.register("facebook", FacebookSettings)
    registry.register("instagram", InstagramSettings)
    registry.register("instagram-standalone", InstagramSettings)
    registry.register("tiktok", TikTokSettings)
    registry.register("youtube", YouTubeSettings)
    registry.register("threads", ThreadsSettings)
    # Platforms without custom settings still resolve to EmptySettings via model_for.
    for empty in ("mastodon", "bluesky", "telegram", "nostr", "vk", "kick"):
        registry.register(empty, EmptySettings)
    return registry


PROVIDER_REGISTRY = _build_default_registry()
