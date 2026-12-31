from __future__ import annotations

from app.providers.api_video_provider import ApiVideoProvider, ApiVideoProviderConfig
from app.providers.video_provider_base import VideoProviderBase


class GrokStyleVideoProvider(ApiVideoProvider):
    """Grok-style video provider.

    Calls the configured real video API with a ``grok`` style hint. When the
    endpoint/API key is not configured it falls back to the manual-browser
    provider (writes the prompt JSON), preserving the previous behaviour.
    """

    name = "grok-style"
    style = "grok"

    def __init__(
        self,
        config: ApiVideoProviderConfig | None = None,
        fallback: VideoProviderBase | None = None,
    ) -> None:
        super().__init__(config=config, fallback=fallback)
