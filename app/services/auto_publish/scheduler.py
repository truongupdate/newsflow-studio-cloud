"""Production-ready auto-publish scheduler."""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

logger = logging.getLogger(__name__)


class AutoPublishScheduler:
    """Manages scheduled auto-publish jobs."""
    
    def __init__(self):
        """Initialize scheduler."""
        self.scheduler = BackgroundScheduler()
        self.jobs: dict[str, dict[str, Any]] = {}
        
    def start(self):
        """Start the scheduler."""
        if not self.scheduler.running:
            self.scheduler.start()
            logger.info("Scheduler started")
    
    def shutdown(self):
        """Shutdown the scheduler."""
        if self.scheduler.running:
            self.scheduler.shutdown()
            logger.info("Scheduler shutdown")
    
    def add_job(
        self,
        job_id: str,
        func: Callable,
        schedule_type: str = "cron",
        **trigger_args
    ) -> bool:
        """Add a scheduled job.
        
        Args:
            job_id: Unique job identifier
            func: Function to execute
            schedule_type: "cron" or "interval"
            **trigger_args: Arguments for the trigger
            
        Cron trigger args:
            hour: int - Hour to run (0-23)
            minute: int - Minute to run (0-59)
            day_of_week: str - e.g. "mon,wed,fri"
            
        Interval trigger args:
            hours: int
            minutes: int
            seconds: int
        """
        try:
            if schedule_type == "cron":
                trigger = CronTrigger(**trigger_args)
            elif schedule_type == "interval":
                trigger = IntervalTrigger(**trigger_args)
            else:
                logger.error(f"Unknown schedule type: {schedule_type}")
                return False
            
            self.scheduler.add_job(
                func,
                trigger=trigger,
                id=job_id,
                replace_existing=True
            )
            
            self.jobs[job_id] = {
                "func": func,
                "schedule_type": schedule_type,
                "trigger_args": trigger_args,
                "added_at": datetime.now()
            }
            
            logger.info(f"Job added: {job_id} ({schedule_type})")
            return True
            
        except Exception as e:
            logger.error(f"Failed to add job {job_id}: {e}")
            return False
    
    def remove_job(self, job_id: str) -> bool:
        """Remove a scheduled job."""
        try:
            self.scheduler.remove_job(job_id)
            if job_id in self.jobs:
                del self.jobs[job_id]
            logger.info(f"Job removed: {job_id}")
            return True
        except Exception as e:
            logger.error(f"Failed to remove job {job_id}: {e}")
            return False
    
    def get_jobs(self) -> list[dict[str, Any]]:
        """Get all scheduled jobs."""
        result = []
        for job_id, info in self.jobs.items():
            job = self.scheduler.get_job(job_id)
            result.append({
                "id": job_id,
                "schedule_type": info["schedule_type"],
                "trigger_args": info["trigger_args"],
                "next_run": job.next_run_time if job else None,
                "added_at": info["added_at"]
            })
        return result
    
    def pause_job(self, job_id: str) -> bool:
        """Pause a job."""
        try:
            self.scheduler.pause_job(job_id)
            logger.info(f"Job paused: {job_id}")
            return True
        except Exception as e:
            logger.error(f"Failed to pause job {job_id}: {e}")
            return False
    
    def resume_job(self, job_id: str) -> bool:
        """Resume a paused job."""
        try:
            self.scheduler.resume_job(job_id)
            logger.info(f"Job resumed: {job_id}")
            return True
        except Exception as e:
            logger.error(f"Failed to resume job {job_id}: {e}")
            return False
