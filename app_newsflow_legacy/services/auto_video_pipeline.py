"""
Auto Video Pipeline - Full workflow orchestrator
Crawl → Script → Media → Voice → Render → Publish
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)


class PipelineStage(str, Enum):
    """Pipeline stages."""
    IDLE = "idle"
    CRAWLING = "crawling"
    SCRIPTING = "scripting"
    MEDIA_FETCH = "media_fetch"
    VOICE_GEN = "voice_gen"
    RENDERING = "rendering"
    PUBLISHING = "publishing"
    COMPLETED = "completed"
    FAILED = "failed"


class PipelineStatus(str, Enum):
    """Overall pipeline status."""
    IDLE = "idle"
    RUNNING = "running"
    PAUSED = "paused"
    STOPPED = "stopped"
    ERROR = "error"


@dataclass
class PipelineConfig:
    """Pipeline configuration."""
    # Crawl settings
    news_sources: list[str] = field(default_factory=list)
    max_articles_per_source: int = 10
    crawl_interval_minutes: int = 60
    
    # Script settings
    script_style: str = "news"
    script_length: str = "medium"
    target_duration_seconds: int = 60
    
    # Media settings
    visual_style: str = "modern"
    min_images_per_video: int = 3
    max_images_per_video: int = 8
    
    # Voice settings
    voice_id: str = "vi-VN-HoaiMyNeural"
    voice_speed: float = 1.0
    
    # Render settings
    render_template: str = "news_basic"
    video_resolution: str = "1080p"
    enable_subtitles: bool = True
    
    # Publish settings
    auto_publish: bool = False
    publish_platforms: list[str] = field(default_factory=lambda: ["youtube"])
    
    # Limits
    max_videos_per_run: int = 3
    stop_on_error: bool = False


@dataclass
class PipelineJob:
    """Single pipeline job (one article → one video)."""
    job_id: str
    article_id: Optional[int] = None
    stage: PipelineStage = PipelineStage.IDLE
    status: PipelineStatus = PipelineStatus.IDLE
    
    # Stage outputs
    article_data: Optional[dict[str, Any]] = None
    script_data: Optional[dict[str, Any]] = None
    media_data: Optional[dict[str, Any]] = None
    voice_data: Optional[dict[str, Any]] = None
    render_data: Optional[dict[str, Any]] = None
    
    # Progress
    progress_percent: int = 0
    current_message: str = ""
    error_message: str = ""
    
    # Timestamps
    created_at: datetime = field(default_factory=datetime.now)
    completed_at: Optional[datetime] = None


class AutoVideoPipeline:
    """Main pipeline orchestrator."""
    
    def __init__(self, config: Optional[PipelineConfig] = None):
        self.config = config or PipelineConfig()
        self.status = PipelineStatus.IDLE
        self.current_jobs: list[PipelineJob] = []
        self.completed_jobs: list[PipelineJob] = []
        self._stop_requested = False
        
        # Callbacks
        self.on_stage_change: Optional[Callable] = None
        self.on_progress: Optional[Callable] = None
        self.on_complete: Optional[Callable] = None

    async def start(self) -> None:
        """Start the pipeline."""
        self.status = PipelineStatus.RUNNING
        self._stop_requested = False
        logger.info("🚀 Pipeline started")

    async def stop(self) -> None:
        """Stop the pipeline."""
        self._stop_requested = True
        self.status = PipelineStatus.STOPPED
        logger.info("⏹ Pipeline stopped")

    def get_status(self) -> dict[str, Any]:
        """Get current pipeline status."""
        return {
            "status": self.status.value,
            "current_jobs": len(self.current_jobs),
            "completed": len(self.completed_jobs),
        }
