"""Database store for auto publish jobs."""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING

from app.services.auto_publish.models import AutoPublishJob, JobStatus, PublishPlatform

if TYPE_CHECKING:
    from app.core.database import AppDatabase


class AutoPublishStore:
    """Store for auto publish jobs."""
    
    def __init__(self, db: AppDatabase):
        """Initialize store with database connection."""
        self.db = db
        self._ensure_table()
    
    def _ensure_table(self) -> None:
        """Create table if it doesn't exist."""
        with self.db.connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS auto_publish_jobs_v2 (
                    id TEXT PRIMARY KEY,
                    config_json TEXT NOT NULL,
                    platforms_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    progress INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    scheduled_time TEXT,
                    output_path TEXT,
                    error_log TEXT,
                    video_url TEXT
                )
            """)
            conn.commit()
    
    def create(self, job: AutoPublishJob) -> None:
        """Create a new job."""
        with self.db.connect() as conn:
            conn.execute("""
                INSERT INTO auto_publish_jobs_v2 
                (id, config_json, platforms_json, status, progress, created_at, updated_at, 
                 scheduled_time, output_path, error_log, video_url)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                job.id,
                json.dumps(job.config),
                json.dumps([p.value for p in job.platforms]),
                job.status.value,
                job.progress,
                job.created_at.isoformat(),
                job.updated_at.isoformat(),
                job.scheduled_time.isoformat() if job.scheduled_time else None,
                job.output_path,
                job.error_log,
                job.video_url,
            ))
            conn.commit()
    
    def get(self, job_id: str) -> AutoPublishJob | None:
        """Get job by ID."""
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM auto_publish_jobs_v2 WHERE id = ?",
                (job_id,)
            ).fetchone()
            
            if not row:
                return None
            
            return self._row_to_job(row)
    
    def get_all(self, limit: int = 100) -> list[AutoPublishJob]:
        """Get all jobs, most recent first."""
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM auto_publish_jobs_v2 ORDER BY created_at DESC LIMIT ?",
                (limit,)
            ).fetchall()
            
            return [self._row_to_job(row) for row in rows]
    
    def update(self, job: AutoPublishJob) -> None:
        """Update existing job."""
        with self.db.connect() as conn:
            conn.execute("""
                UPDATE auto_publish_jobs_v2 
                SET config_json = ?, platforms_json = ?, status = ?, progress = ?,
                    updated_at = ?, scheduled_time = ?, output_path = ?, 
                    error_log = ?, video_url = ?
                WHERE id = ?
            """, (
                json.dumps(job.config),
                json.dumps([p.value for p in job.platforms]),
                job.status.value,
                job.progress,
                job.updated_at.isoformat(),
                job.scheduled_time.isoformat() if job.scheduled_time else None,
                job.output_path,
                job.error_log,
                job.video_url,
                job.id,
            ))
            conn.commit()
    
    def delete(self, job_id: str) -> None:
        """Delete a job."""
        with self.db.connect() as conn:
            conn.execute("DELETE FROM auto_publish_jobs_v2 WHERE id = ?", (job_id,))
            conn.commit()
    
    def _row_to_job(self, row: sqlite3.Row) -> AutoPublishJob:
        """Convert database row to job object."""
        from datetime import datetime
        
        return AutoPublishJob(
            id=row["id"],
            config=json.loads(row["config_json"]),
            platforms=[PublishPlatform(p) for p in json.loads(row["platforms_json"])],
            status=JobStatus(row["status"]),
            progress=row["progress"],
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
            scheduled_time=datetime.fromisoformat(row["scheduled_time"]) if row["scheduled_time"] else None,
            output_path=row["output_path"],
            error_log=row["error_log"],
            video_url=row["video_url"],
        )
