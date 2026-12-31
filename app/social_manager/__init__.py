"""Postiz Public API integration (``social_manager``).

Uỷ quyền toàn bộ logic đăng bài đa nền tảng cho Postiz Public API. Module này chỉ
là API client + service layer + UI; không tự cài đặt OAuth/upload/publish của từng
mạng xã hội.
"""
from __future__ import annotations

from app.social_manager.exceptions import (
    PostizAuthError,
    PostizError,
    PostizNetworkError,
    PostizRateLimitError,
    PostizServerError,
    PostizValidationError,
)
from app.social_manager.models import (
    ConnectionStatus,
    CreatePostRequest,
    CreatePostResult,
    Customer,
    Integration,
    MediaFile,
    MediaRef,
    Post,
    PostContentItem,
    PostItem,
    QueueItem,
    TagItem,
    map_post_state,
    to_utc_iso,
)

__all__ = [
    "PostizError",
    "PostizAuthError",
    "PostizValidationError",
    "PostizRateLimitError",
    "PostizServerError",
    "PostizNetworkError",
    "Customer",
    "Integration",
    "MediaFile",
    "MediaRef",
    "TagItem",
    "PostContentItem",
    "PostItem",
    "CreatePostRequest",
    "CreatePostResult",
    "Post",
    "ConnectionStatus",
    "QueueItem",
    "to_utc_iso",
    "map_post_state",
]
