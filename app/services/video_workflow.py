"""Automated video content workflow."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from app.services.ai_script import AIScriptGenerator, ContentType
from app.services.video_generator import VideoGenerator, VideoConfig


logger = logging.getLogger(__name__)


class AutoVideoWorkflow:
    """Automated workflow: Topic -> Script -> Video -> Ready to publish."""
    
    def __init__(
        self,
        ai_generator: AIScriptGenerator,
        video_generator: VideoGenerator
    ):
        """Initialize workflow.
        
        Args:
            ai_generator: AI script generator
            video_generator: Video generator service
        """
        self.ai_generator = ai_generator
        self.video_generator = video_generator
    
    def create_video_from_topic(
        self,
        topic: str,
        content_type: ContentType = "story",
        duration_seconds: int = 60,
        video_style: str = "cinematic",
        output_dir: Path | str = "output/auto_videos"
    ) -> dict[str, Any]:
        """Full workflow: topic -> script -> video.
        
        Args:
            topic: Video topic
            content_type: Content type
            duration_seconds: Target duration
            video_style: Visual style
            output_dir: Output directory
            
        Returns:
            Dict with: script, video_path, metadata
        """
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        
        logger.info(f"Starting auto-workflow for: {topic}")
        
        # Step 1: Generate script
        logger.info("Generating script...")
        script_result = self.ai_generator.generate_script(
            topic=topic,
            content_type=content_type,
            duration_seconds=duration_seconds,
            tone="engaging",
            target_audience="social media users"
        )
        
        full_script = script_result["full_script"]
        logger.info(f"Script generated ({len(full_script)} chars)")
        
        # Step 2: Generate video
        logger.info("Generating video...")
        
        # Create video config
        video_config = VideoConfig(
            title=topic,
            script=full_script,
            duration=duration_seconds,
            style=video_style,
            output_path=output_dir / f"{self._sanitize_filename(topic)}.mp4"
        )
        
        video_path = self.video_generator.generate(video_config)
        logger.info(f"Video generated: {video_path}")
        
        # Step 3: Save script alongside video
        script_path = video_path.with_suffix(".txt")
        script_path.write_text(full_script, encoding="utf-8")
        
        return {
            "topic": topic,
            "script": script_result,
            "video_path": str(video_path),
            "script_path": str(script_path),
            "duration": duration_seconds,
            "content_type": content_type,
            "status": "completed"
        }
    
    def create_video_from_reddit(
        self,
        post_data: dict[str, Any],
        content_type: ContentType = "funny",
        duration_seconds: int = 30,
        output_dir: Path | str = "output/reddit_videos"
    ) -> dict[str, Any]:
        """Create video from Reddit post.
        
        Args:
            post_data: Reddit post dict with keys: title, url, subreddit, score
            content_type: Content type
            duration_seconds: Target duration
            output_dir: Output directory
            
        Returns:
            Result dict with video path and metadata
        """
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        
        post_title = post_data.get("title", "Reddit Post")
        post_url = post_data.get("url", "")
        subreddit = post_data.get("subreddit", "unknown")
        
        logger.info(f"Creating video from r/{subreddit}: {post_title}")
        
        # Generate script from Reddit post
        script_result = self.ai_generator.generate_from_reddit_post(
            post_title=post_title,
            post_url=post_url,
            subreddit=subreddit,
            content_type=content_type,
            duration_seconds=duration_seconds
        )
        
        full_script = script_result["full_script"]
        
        # Generate video
        video_config = VideoConfig(
            title=f"{post_title} (r/{subreddit})",
            script=full_script,
            duration=duration_seconds,
            style="reddit_style",
            output_path=output_dir / f"reddit_{self._sanitize_filename(post_title)}.mp4",
            metadata={
                "source": "reddit",
                "subreddit": subreddit,
                "post_url": post_url,
                "score": post_data.get("score", 0)
            }
        )
        
        video_path = self.video_generator.generate(video_config)
        
        # Save script
        script_path = video_path.with_suffix(".txt")
        script_path.write_text(full_script, encoding="utf-8")
        
        return {
            "reddit_post": post_data,
            "script": script_result,
            "video_path": str(video_path),
            "script_path": str(script_path),
            "subreddit": subreddit,
            "status": "completed"
        }
    
    def batch_create_videos(
        self,
        topics: list[str],
        content_type: ContentType = "story",
        duration_seconds: int = 60,
        output_dir: Path | str = "output/batch_videos"
    ) -> list[dict[str, Any]]:
        """Batch create multiple videos.
        
        Args:
            topics: List of topics
            content_type: Content type for all videos
            duration_seconds: Duration for all videos
            output_dir: Output directory
            
        Returns:
            List of result dicts
        """
        results = []
        
        for i, topic in enumerate(topics, 1):
            logger.info(f"Processing {i}/{len(topics)}: {topic}")
            
            try:
                result = self.create_video_from_topic(
                    topic=topic,
                    content_type=content_type,
                    duration_seconds=duration_seconds,
                    output_dir=output_dir
                )
                results.append(result)
                
            except Exception as e:
                logger.error(f"Failed to create video for '{topic}': {e}")
                results.append({
                    "topic": topic,
                    "status": "failed",
                    "error": str(e)
                })
        
        logger.info(f"Batch completed: {len([r for r in results if r['status'] == 'completed'])}/{len(topics)} successful")
        
        return results
    
    @staticmethod
    def _sanitize_filename(text: str) -> str:
        """Sanitize text for use as filename."""
        # Remove invalid characters
        invalid_chars = '<>:"/\\|?*'
        for char in invalid_chars:
            text = text.replace(char, '')
        
        # Limit length
        if len(text) > 100:
            text = text[:100]
        
        # Replace spaces
        text = text.replace(' ', '_')
        
        return text.strip('_')
