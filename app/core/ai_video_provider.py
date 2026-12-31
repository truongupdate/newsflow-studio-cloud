from __future__ import annotations

from app.providers.api_video_provider import (
    ApiVideoProviderConfig,
    CustomApiVideoProvider,
    build_api_video_config,
)
from app.providers.grok_style_provider import GrokStyleVideoProvider
from app.providers.manual_browser_provider import ManualBrowserVideoProvider
from app.providers.veo_style_provider import VeoStyleVideoProvider
from app.providers.video_provider_base import VideoGenerationRequest, VideoGenerationResult, VideoProviderBase


class AiVideoProviderRegistry:
    def __init__(self, config=None):
        """Build the provider registry.

        ``config`` is an optional ``AppConfig``. When provided, the real-API
        providers (grok-style/veo-style/custom) are wired with the configured
        endpoint + API key; otherwise they fall back to the manual-browser
        provider until the API is configured in Settings.
        """

        self.config = config
        api_config: ApiVideoProviderConfig = build_api_video_config(config)
        self.providers: dict[str, VideoProviderBase] = {
            "manual": ManualBrowserVideoProvider(),
            "grok-style": GrokStyleVideoProvider(config=api_config),
            "veo-style": VeoStyleVideoProvider(config=api_config),
            "custom": CustomApiVideoProvider(config=api_config),
        }

    def register(self, provider: VideoProviderBase) -> None:
        self.providers[provider.name] = provider

    def get(self, name: str) -> VideoProviderBase:
        if name not in self.providers:
            raise KeyError(f"Video provider chưa được cấu hình: {name}")
        return self.providers[name]

    def generate(self, provider_name: str, request: VideoGenerationRequest) -> VideoGenerationResult:
        return self.get(provider_name).generate(request)
