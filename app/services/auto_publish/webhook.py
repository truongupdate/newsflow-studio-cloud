"""Webhook notification system for job status updates."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any
import requests

logger = logging.getLogger(__name__)


class WebhookNotifier:
    """Send notifications via webhooks."""
    
    def __init__(self, webhook_url: str | None = None):
        """Initialize notifier.
        
        Args:
            webhook_url: Webhook URL (Discord, Slack, custom, etc.)
        """
        self.webhook_url = webhook_url
    
    def notify_job_started(self, job_id: str, subreddit: str):
        """Notify when job starts."""
        payload = {
            "event": "job_started",
            "job_id": job_id,
            "subreddit": subreddit,
            "timestamp": datetime.now().isoformat()
        }
        self._send(payload, f"🚀 Job Started: {job_id}")
    
    def notify_job_completed(self, job_id: str, items_published: int, platforms: list[str]):
        """Notify when job completes."""
        payload = {
            "event": "job_completed",
            "job_id": job_id,
            "items_published": items_published,
            "platforms": platforms,
            "timestamp": datetime.now().isoformat()
        }
        self._send(
            payload,
            f"✅ Job Completed: {job_id} - Published {items_published} items to {', '.join(platforms)}"
        )
    
    def notify_job_failed(self, job_id: str, error: str):
        """Notify when job fails."""
        payload = {
            "event": "job_failed",
            "job_id": job_id,
            "error": error,
            "timestamp": datetime.now().isoformat()
        }
        self._send(payload, f"❌ Job Failed: {job_id} - {error}")
    
    def notify_publish_success(self, platform: str, title: str):
        """Notify successful publish."""
        payload = {
            "event": "publish_success",
            "platform": platform,
            "title": title,
            "timestamp": datetime.now().isoformat()
        }
        self._send(payload, f"✅ Published to {platform}: {title}")
    
    def notify_publish_failed(self, platform: str, title: str, error: str):
        """Notify failed publish."""
        payload = {
            "event": "publish_failed",
            "platform": platform,
            "title": title,
            "error": error,
            "timestamp": datetime.now().isoformat()
        }
        self._send(payload, f"❌ Failed to publish to {platform}: {title} - {error}")
    
    def _send(self, payload: dict[str, Any], message: str):
        """Send webhook notification.
        
        Args:
            payload: JSON payload
            message: Human-readable message
        """
        if not self.webhook_url:
            logger.debug(f"No webhook configured: {message}")
            return
        
        try:
            # Detect webhook type and format accordingly
            if "discord.com" in self.webhook_url:
                # Discord format
                data = {"content": message, "embeds": [{"description": str(payload)}]}
            elif "slack.com" in self.webhook_url:
                # Slack format
                data = {"text": message, "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": str(payload)}}]}
            else:
                # Generic JSON
                data = {"message": message, **payload}
            
            response = requests.post(
                self.webhook_url,
                json=data,
                timeout=5
            )
            response.raise_for_status()
            logger.info(f"Webhook sent: {message}")
            
        except Exception as e:
            logger.error(f"Webhook send failed: {e}")
