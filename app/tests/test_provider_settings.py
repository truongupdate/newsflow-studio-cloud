from __future__ import annotations

import pytest

from app.social_manager.exceptions import PostizValidationError
from app.social_manager.settings_registry import (
    PROVIDER_REGISTRY,
    EmptySettings,
    ProviderSettings,
    ProviderSettingsRegistry,
    TikTokSettings,
)


def test_build_injects_correct_type_for_identifier():
    settings = PROVIDER_REGISTRY.build("threads", {})
    payload = settings.to_payload()
    assert payload == {"__type": "threads"}


def test_x_settings_defaults_and_payload():
    settings = PROVIDER_REGISTRY.build("x", {"who_can_reply_post": "everyone"})
    payload = settings.to_payload()
    assert payload["__type"] == "x"
    assert payload["who_can_reply_post"] == "everyone"
    assert payload["made_with_ai"] is False


def test_tiktok_requires_privacy_and_interaction_fields():
    with pytest.raises(PostizValidationError) as excinfo:
        PROVIDER_REGISTRY.build("tiktok", {})
    # The error names a concrete missing field rather than a generic message.
    assert excinfo.value.field in {
        "privacy_level",
        "duet",
        "stitch",
        "comment",
    }


def test_tiktok_full_settings_payload_uses_real_enums():
    settings = PROVIDER_REGISTRY.build(
        "tiktok",
        {
            "title": "Clip",
            "privacy_level": "PUBLIC_TO_EVERYONE",
            "duet": True,
            "stitch": False,
            "comment": True,
            "autoAddMusic": "no",
            "brand_content_toggle": False,
            "brand_organic_toggle": False,
            "content_posting_method": "DIRECT_POST",
        },
    )
    assert isinstance(settings, TikTokSettings)
    payload = settings.to_payload()
    assert payload["privacy_level"] == "PUBLIC_TO_EVERYONE"
    assert payload["content_posting_method"] == "DIRECT_POST"


def test_tiktok_rejects_invalid_privacy_enum():
    with pytest.raises(PostizValidationError):
        PROVIDER_REGISTRY.build(
            "tiktok",
            {
                "privacy_level": "PUBLIC",  # invalid enum
                "duet": True,
                "stitch": True,
                "comment": True,
                "autoAddMusic": "no",
                "brand_content_toggle": False,
                "brand_organic_toggle": False,
                "content_posting_method": "DIRECT_POST",
            },
        )


def test_youtube_requires_title_length():
    with pytest.raises(PostizValidationError):
        PROVIDER_REGISTRY.build("youtube", {"title": "x", "type": "public"})  # too short

    settings = PROVIDER_REGISTRY.build("youtube", {"title": "Hello", "type": "unlisted"})
    payload = settings.to_payload()
    assert payload["title"] == "Hello"
    assert payload["type"] == "unlisted"
    assert payload["selfDeclaredMadeForKids"] == "no"


def test_instagram_requires_post_type_and_shares_schema_with_standalone():
    with pytest.raises(PostizValidationError):
        PROVIDER_REGISTRY.build("instagram", {})

    feed = PROVIDER_REGISTRY.build("instagram", {"post_type": "post"})
    story = PROVIDER_REGISTRY.build("instagram-standalone", {"post_type": "story"})
    assert feed.to_payload()["__type"] == "instagram"
    assert story.to_payload()["__type"] == "instagram-standalone"


def test_facebook_url_optional():
    settings = PROVIDER_REGISTRY.build("facebook", {})
    assert settings.to_payload() == {"__type": "facebook"}


def test_required_fields_lists_only_mandatory():
    required = PROVIDER_REGISTRY.required_fields("tiktok")
    assert "privacy_level" in required
    assert "__type" not in required
    assert "type_" not in required
    # Optional fields with defaults are not required.
    assert "title" not in required


def test_unknown_platform_falls_back_to_empty_settings():
    settings = PROVIDER_REGISTRY.build("linkedin", {})
    assert isinstance(settings, EmptySettings)
    assert settings.to_payload() == {"__type": "linkedin"}


def test_registry_is_open_for_extension():
    registry = ProviderSettingsRegistry()

    class Foo(ProviderSettings):
        pass

    assert not registry.is_registered("foo")
    registry.register("foo", Foo)
    assert registry.is_registered("foo")
    assert isinstance(registry.build("foo", {}), Foo)
