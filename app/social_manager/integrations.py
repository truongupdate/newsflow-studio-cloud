"""Integrations (connected channels) service.

Wraps ``GET /is-connected``, ``GET /integrations``, ``GET /social/{identifier}``
and ``DELETE /integrations/{id}``.
"""
from __future__ import annotations

from app.social_manager.client import PostizHttpClient
from app.social_manager.exceptions import PostizValidationError
from app.social_manager.models import ConnectionStatus, Integration


class IntegrationsService:
    def __init__(self, client: PostizHttpClient) -> None:
        self.client = client

    def is_connected(self) -> bool:
        """Verify the current credential is valid (R1.1)."""
        response = self.client.get("/is-connected")
        status = ConnectionStatus.model_validate(response.json_body or {})
        return status.connected

    def list(self) -> list[Integration]:
        """Return all connected channels (R4.1)."""
        response = self.client.get("/integrations")
        body = response.json_body or []
        if not isinstance(body, list):
            return []
        return [Integration.model_validate(item) for item in body if isinstance(item, dict)]

    def list_target_first(self) -> list[Integration]:
        """All integrations, with the 6 target platforms surfaced first (R4.6)."""
        integrations = self.list()
        return sorted(integrations, key=lambda i: (not i.is_target_platform, i.name.lower()))

    def connect_url(self, identifier: str, refresh: str | None = None) -> str:
        """Get an OAuth authorization URL to connect a new channel (R5.1).

        Raises ``PostizValidationError`` for platforms that need an external URL
        (Postiz returns 400) so the UI can guide the user to the dashboard (R5.3).
        """
        params = {"refresh": refresh} if refresh else None
        try:
            response = self.client.get(f"/social/{identifier}", params=params)
        except PostizValidationError as exc:
            raise PostizValidationError(
                f"Nền tảng '{identifier}' không hỗ trợ kết nối qua API "
                "(cần external URL). Hãy kết nối trong dashboard Postiz.",
                status=getattr(exc, "status", 400),
                field="integration",
            ) from exc
        body = response.json_body or {}
        url = str(body.get("url") or "") if isinstance(body, dict) else ""
        if not url:
            raise PostizValidationError(
                f"Postiz không trả về URL kết nối cho '{identifier}'.", field="integration"
            )
        return url

    def delete(self, integration_id: str) -> None:
        """Disconnect a channel (and its scheduled posts) by integration ID."""
        self.client.delete(f"/integrations/{integration_id}")
