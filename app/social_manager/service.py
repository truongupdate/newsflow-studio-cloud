"""Facade that wires the Postiz client to the four sub-services.

UI talks only to ``SocialManagerService`` — never to the HTTP client directly.
"""
from __future__ import annotations

from app.social_manager.auth import PostizCredentials, PostizCredentialStore
from app.social_manager.client import LogSink, PostizHttpClient, PostizTransport
from app.social_manager.exceptions import PostizAuthError
from app.social_manager.integrations import IntegrationsService
from app.social_manager.media import MediaService
from app.social_manager.posts import PostsService
from app.social_manager.queue_store import PostQueueStore
from app.social_manager.scheduler import SchedulerService


class SocialManagerService:
    def __init__(
        self,
        credentials: PostizCredentials,
        *,
        transport: PostizTransport | None = None,
        queue_store: PostQueueStore | None = None,
        on_log: LogSink | None = None,
    ) -> None:
        self.credentials = credentials
        self.client = PostizHttpClient(
            credentials.base_url,
            credentials.build_auth(),
            transport=transport,
            on_log=on_log,
        )
        self.queue_store = queue_store or PostQueueStore()
        self.integrations = IntegrationsService(self.client)
        self.media = MediaService(self.client)
        self.posts = PostsService(self.client, queue_store=self.queue_store)
        self.scheduler = SchedulerService(self.client)

    def is_connected(self) -> bool:
        return self.integrations.is_connected()


def build_service(
    *,
    store: PostizCredentialStore | None = None,
    transport: PostizTransport | None = None,
    queue_store: PostQueueStore | None = None,
    on_log: LogSink | None = None,
) -> SocialManagerService:
    """Construct a service from stored credentials.

    Raises ``PostizAuthError`` if no credential is configured yet.
    """
    creds = (store or PostizCredentialStore()).load()
    if not creds.has_credential:
        raise PostizAuthError("Chưa cấu hình Postiz API key hoặc OAuth token.")
    return SocialManagerService(
        creds, transport=transport, queue_store=queue_store, on_log=on_log
    )
