from __future__ import annotations

from app.providers.api_video_provider import ApiVideoProvider, ApiVideoProviderConfig
from app.providers.video_provider_base import VideoProviderBase


class VeoStyleVideoProvider(ApiVideoProvider):
    """Veo-style video provider.

    Calls the configured real video API with a ``veo`` style hint. When the
    endpoint/API key is not configured it falls back to the manual-browser
    provider (writes the prompt JSON), preserving the previous behaviour.
    """

    name = "veo-style"
    style = "veo"

    def __init__(
        self,
        config: ApiVideoProviderConfig | None = None,
        fallback: VideoProviderBase | None = None,
    ) -> None:
        super().__init__(config=config, fallback=fallback)
