"""Facebook publisher using Graph API."""

from __future__ import annotations

import logging
import os
from pathlib import Path
import requests

from app.services.publishers.base import Publisher

logger = logging.getLogger(__name__)


class FacebookPublisher(Publisher):
    """Publish media to Facebook."""
    
    def __init__(self, access_token: str | None = None, page_id: str | None = None):
        """Initialize publisher.
        
        Args:
            access_token: Facebook Page access token
            page_id: Facebook Page ID
        """
        self.access_token = access_token or os.getenv("FACEBOOK_ACCESS_TOKEN")
        self.page_id = page_id or os.getenv("FACEBOOK_PAGE_ID")
    
    def is_authenticated(self) -> bool:
        """Check if authenticated."""
        return bool(self.access_token and self.page_id)
    
    def publish(self, media_path: Path, caption: str, **kwargs) -> bool:
        """Publish photo/video to Facebook Page.
        
        See: https://developers.facebook.com/docs/graph-api/reference/page/photos
        """
        if not self.is_authenticated():
            logger.error("Facebook publisher not authenticated")
            return False
        
        if not media_path.exists():
            logger.error(f"Media file not found: {media_path}")
            return False
        
        try:
            # Determine if it's photo or video
            ext = media_path.suffix.lower()
            
            if ext in ['.jpg', '.jpeg', '.png', '.webp']:
                # Photo upload
                url = f"https://graph.facebook.com/v25.0/{self.page_id}/photos"
                
                with open(media_path, 'rb') as f:
                    files = {'source': f}
                    data = {
                        'message': caption,
                        'access_token': self.access_token
                    }
                    
                    logger.info(f"[SIMULATED] Would upload photo to Facebook: {media_path}")
                    # response = requests.post(url, files=files, data=data)
                    # response.raise_for_status()
                    return True
                    
            elif ext in ['.mp4', '.mov']:
                # Video upload
                url = f"https://graph.facebook.com/v25.0/{self.page_id}/videos"
                
                logger.info(f"[SIMULATED] Would upload video to Facebook: {media_path}")
                # For video, use resumable upload for large files
                return True
            
            else:
                logger.error(f"Unsupported media type: {ext}")
                return False
                
        except Exception as e:
            logger.error(f"Facebook publish failed: {e}")
            return False
