"""Real Reddit scraper using PRAW for production use."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any
import urllib.request

import praw
from praw.models import Subreddit

logger = logging.getLogger(__name__)


class RedditScraper:
    """Production-ready Reddit content scraper."""
    
    def __init__(
        self,
        client_id: str | None = None,
        client_secret: str | None = None,
        user_agent: str | None = None
    ):
        """Initialize Reddit client."""
        self.client_id = client_id or os.getenv("REDDIT_CLIENT_ID")
        self.client_secret = client_secret or os.getenv("REDDIT_CLIENT_SECRET")
        self.user_agent = user_agent or os.getenv("REDDIT_USER_AGENT", "AutoPublishBot/1.0")
        self._reddit: praw.Reddit | None = None
        
    @property
    def reddit(self) -> praw.Reddit | None:
        """Lazy initialize Reddit client."""
        if not self._reddit and self.client_id and self.client_secret:
            try:
                self._reddit = praw.Reddit(
                    client_id=self.client_id,
                    client_secret=self.client_secret,
                    user_agent=self.user_agent,
                    check_for_async=False
                )
                logger.info("Reddit client initialized")
            except Exception as e:
                logger.error(f"Failed to initialize Reddit: {e}")
                self._reddit = None
        return self._reddit
    
    def is_configured(self) -> bool:
        """Check if Reddit API credentials are configured."""
        return bool(self.client_id and self.client_secret)
    
    def scrape(
        self,
        subreddit: str,
        output_dir: Path,
        sort: str = "hot",
        time_filter: str = "day",
        limit: int = 25,
        min_score: int = 10
    ) -> list[dict[str, Any]]:
        """Scrape images from a subreddit."""
        if not self.is_configured():
            logger.error("Reddit API not configured")
            return []
        
        if not self.reddit:
            return []
        
        output_dir.mkdir(parents=True, exist_ok=True)
        
        try:
            sub: Subreddit = self.reddit.subreddit(subreddit)
            
            if sort == "hot":
                submissions = sub.hot(limit=limit)
            elif sort == "new":
                submissions = sub.new(limit=limit)
            elif sort == "top":
                submissions = sub.top(time_filter=time_filter, limit=limit)
            elif sort == "rising":
                submissions = sub.rising(limit=limit)
            else:
                submissions = sub.hot(limit=limit)
            
            results = []
            for submission in submissions:
                if submission.score < min_score:
                    continue
                
                if hasattr(submission, "url") and submission.url.endswith(
                    (".jpg", ".jpeg", ".png", ".gif", ".webp")
                ):
                    try:
                        filename = f"reddit_{submission.id}{Path(submission.url).suffix}"
                        output_path = output_dir / filename
                        urllib.request.urlretrieve(submission.url, output_path)
                        
                        results.append({
                            "path": output_path,
                            "title": submission.title,
                            "url": submission.url,
                            "score": submission.score,
                            "id": submission.id
                        })
                        logger.info(f"Downloaded: {submission.title} (score: {submission.score})")
                    except Exception as e:
                        logger.warning(f"Failed to download {submission.url}: {e}")
            
            logger.info(f"Collected {len(results)} images from r/{subreddit}")
            return results
            
        except Exception as e:
            logger.error(f"Reddit scrape failed: {e}")
            return []
