"""Publisher factory."""

from __future__ import annotations

from app.services.publishers.base import Publisher
from app.services.publishers.tiktok import TikTokPublisher
from app.services.publishers.youtube import YouTubePublisher
from app.services.publishers.facebook import FacebookPublisher


class PublisherFactory:
    """Factory for creating publishers."""
    
    def get_publisher(self, platform: str) -> Publisher:
        """Get publisher instance for platform.
        
        Args:
            platform: "tiktok", "youtube", or "facebook"
            
        Returns:
            Publisher instance
            
        Raises:
            ValueError: If platform is unknown
        """
        platform = platform.lower()
        
        if platform == "tiktok":
            return TikTokPublisher()
        elif platform == "youtube":
            return YouTubePublisher()
        elif platform == "facebook":
            return FacebookPublisher()
        else:
            raise ValueError(f"Unknown platform: {platform}")
