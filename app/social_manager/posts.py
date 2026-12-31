"""Posts service: build/create/list/delete/change-status.

Builds the exact Postiz ``POST /posts`` payload, sends a single request for many
integrations (R9.2), maps the response to local queue items, and reads back the
calendar via ``GET /posts``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from app.social_manager.client import PostizHttpClient
from app.social_manager.models import (
    CreatePostRequest,
    CreatePostResult,
    Integration,
    MediaRef,
    Post,
    PostContentItem,
    PostItem,
    PostType,
    QueueItem,
    TagItem,
    map_post_state,
    to_utc_iso,
)
from app.social_manager.queue_store import PostQueueStore
from app.social_manager.settings_registry import PROVIDER_REGISTRY, ProviderSettingsRegistry


@dataclass(slots=True)
class PostTargetInput:
    """A single platform target for a post."""

    integration: Integration
    raw_settings: dict = field(default_factory=dict)
    # Per-target content/media override; falls back to the shared content.
    content: str | None = None
    media: list[MediaRef] = field(default_factory=list)


class PostPayloadBuilder:
    """Assembles a validated ``CreatePostRequest`` from UI-level inputs."""

    def __init__(self, registry: ProviderSettingsRegistry | None = None) -> None:
        self.registry = registry or PROVIDER_REGISTRY

    def build(
        self,
        *,
        targets: list[PostTargetInput],
        content: str,
        media: list[MediaRef] | None = None,
        post_type: PostType = "now",
        date: datetime | None = None,
        short_link: bool = False,
        tags: list[TagItem] | None = None,
    ) -> CreatePostRequest:
        if not targets:
            from app.social_manager.exceptions import PostizValidationError

            raise PostizValidationError("Cần chọn ít nhất một tài khoản để đăng.", field="targets")

        shared_media = media or []
        posts: list[PostItem] = []
        for target in targets:
            # __type is always injected from the integration identifier (R9.3).
            settings = self.registry.build(target.integration.identifier, target.raw_settings)
            item_content = target.content if target.content is not None else content
            item_media = target.media or shared_media
            posts.append(
                PostItem(
                    integration={"id": target.integration.id},
                    value=[PostContentItem(content=item_content, image=list(item_media))],
                    settings=settings.to_payload(),
                )
            )

        return CreatePostRequest(
            type=post_type,
            date=date or datetime.now().astimezone(),
            shortLink=short_link,
            tags=tags or [],
            posts=posts,
        )


class PostsService:
    def __init__(
        self,
        client: PostizHttpClient,
        *,
        queue_store: PostQueueStore | None = None,
        builder: PostPayloadBuilder | None = None,
    ) -> None:
        self.client = client
        self.queue_store = queue_store
        self.builder = builder or PostPayloadBuilder()

    def create(self, request: CreatePostRequest) -> list[CreatePostResult]:
        """Create/schedule a post for one or more integrations in a single call.

        ``allow_retry=False`` keeps the request idempotent: a successful submit is
        never auto-replayed at the result level (R11.6).
        """
        response = self.client.post("/posts", json=request.to_payload(), allow_retry=False)
        body = response.json_body or []
        results = [CreatePostResult.model_validate(item) for item in body if isinstance(item, dict)]
        self._record_results(request, results)
        return results

    def list(self, start: datetime, end: datetime) -> list[Post]:
        params = {"startDate": to_utc_iso(start), "endDate": to_utc_iso(end)}
        response = self.client.get("/posts", params=params)
        body = response.json_body or {}
        items = body.get("posts", []) if isinstance(body, dict) else []
        posts = [Post.model_validate(item) for item in items if isinstance(item, dict)]
        if self.queue_store is not None:
            self.queue_store.sync_from_remote(posts)
        return posts

    def delete(self, post_id: str) -> str:
        response = self.client.delete(f"/posts/{post_id}")
        if self.queue_store is not None:
            self.queue_store.delete(post_id)
        body = response.json_body or {}
        return str(body.get("id", post_id)) if isinstance(body, dict) else post_id

    def change_status(self, post_id: str, status: str) -> dict:
        """Move a post between ``draft`` and ``schedule`` (R12.7)."""
        response = self.client.put(f"/posts/{post_id}/status", json={"status": status})
        return response.json_body or {}

    def _record_results(self, request: CreatePostRequest, results: list[CreatePostResult]) -> None:
        if self.queue_store is None:
            return
        local_state = map_post_state(_type_to_state(request.type))
        # Map each result back to its integration's content for the queue row.
        content_by_integration: dict[str, str] = {}
        platform_lookup: dict[str, str] = {}
        for item in request.posts:
            integration_id = str(item.integration.get("id", ""))
            content_by_integration[integration_id] = item.value[0].content if item.value else ""
            platform_lookup[integration_id] = str(item.settings.get("__type", ""))
        for result in results:
            self.queue_store.upsert(
                QueueItem(
                    post_id=result.postId,
                    integration_id=result.integration,
                    platform=platform_lookup.get(result.integration, ""),
                    content=content_by_integration.get(result.integration, ""),
                    publish_date=request.date,
                    local_state=local_state,
                )
            )


def _type_to_state(post_type: PostType) -> str:
    return {"draft": "DRAFT", "schedule": "QUEUE", "now": "QUEUE"}.get(post_type, "QUEUE")
