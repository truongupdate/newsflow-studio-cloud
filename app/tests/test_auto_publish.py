"""Tests for Auto Publish feature."""

from __future__ import annotations

import tempfile
from datetime import datetime
from pathlib import Path

import pytest

from app.core.database import AppDatabase
from app.providers.local_provider import LocalMockProvider
from app.services.auto_publish.collectors import LocalFolderCollector
from app.services.auto_publish.models import AutoPublishJob, JobStatus, PublishPlatform
from app.services.auto_publish.pipeline import AutoPublishPipeline
from app.services.auto_publish.publishers import TikTokPublisher, YouTubePublisher, FacebookPublisher
from app.services.auto_publish.store import AutoPublishStore


class TestAutoPublishModels:
    """Test job models."""
    
    def test_job_creation(self):
        """Test creating a job."""
        job = AutoPublishJob(
            id="test-123",
            config={"source": "/test"},
            platforms=[PublishPlatform.TIKTOK],
            status=JobStatus.PENDING
        )
        
        assert job.id == "test-123"
        assert job.status == JobStatus.PENDING
        assert PublishPlatform.TIKTOK in job.platforms
    
    def test_job_to_dict(self):
        """Test job serialization."""
        job = AutoPublishJob(
            id="test-456",
            config={"source": "/test"},
            platforms=[PublishPlatform.YOUTUBE, PublishPlatform.FACEBOOK]
        )
        
        data = job.to_dict()
        
        assert data["id"] == "test-456"
        assert data["status"] == "pending"
        assert "youtube" in data["platforms"]
        assert "facebook" in data["platforms"]


class TestAutoPublishStore:
    """Test job storage."""
    
    @pytest.fixture
    def db(self):
        """Create test database."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db = AppDatabase(Path(tmpdir) / "test.db")
            yield db
    
    @pytest.fixture
    def store(self, db):
        """Create test store."""
        return AutoPublishStore(db)
    
    def test_create_and_get_job(self, store):
        """Test creating and retrieving a job."""
        job = AutoPublishJob(
            id="test-789",
            config={"source": "/images"},
            platforms=[PublishPlatform.TIKTOK]
        )
        
        store.create(job)
        retrieved = store.get("test-789")
        
        assert retrieved is not None
        assert retrieved.id == "test-789"
        assert retrieved.config["source"] == "/images"
    
    def test_update_job(self, store):
        """Test updating a job."""
        job = AutoPublishJob(
            id="test-update",
            config={"source": "/test"},
            platforms=[PublishPlatform.YOUTUBE]
        )
        
        store.create(job)
        
        job.status = JobStatus.RENDERING
        job.progress = 70
        store.update(job)
        
        retrieved = store.get("test-update")
        assert retrieved.status == JobStatus.RENDERING
        assert retrieved.progress == 70
    
    def test_get_all_jobs(self, store):
        """Test listing all jobs."""
        job1 = AutoPublishJob(id="job-1", config={}, platforms=[PublishPlatform.TIKTOK])
        job2 = AutoPublishJob(id="job-2", config={}, platforms=[PublishPlatform.YOUTUBE])
        
        store.create(job1)
        store.create(job2)
        
        all_jobs = store.get_all()
        
        assert len(all_jobs) == 2
        job_ids = [j.id for j in all_jobs]
        assert "job-1" in job_ids
        assert "job-2" in job_ids
    
    def test_delete_job(self, store):
        """Test deleting a job."""
        job = AutoPublishJob(id="delete-me", config={}, platforms=[PublishPlatform.FACEBOOK])
        
        store.create(job)
        assert store.get("delete-me") is not None
        
        store.delete("delete-me")
        assert store.get("delete-me") is None


class TestCollectors:
    """Test content collectors."""
    
    def test_local_folder_collector(self):
        """Test collecting from local folder."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            
            # Create test images
            (tmppath / "image1.jpg").touch()
            (tmppath / "image2.png").touch()
            (tmppath / "not_image.txt").touch()
            
            collector = LocalFolderCollector()
            images = collector.collect(str(tmppath))
            
            assert len(images) == 2
            assert all(p.suffix.lower() in (".jpg", ".png") for p in images)
    
    def test_empty_folder(self):
        """Test collecting from empty folder."""
        with tempfile.TemporaryDirectory() as tmpdir:
            collector = LocalFolderCollector()
            images = collector.collect(tmpdir)
            
            assert len(images) == 0
    
    def test_nonexistent_folder(self):
        """Test collecting from nonexistent folder."""
        collector = LocalFolderCollector()
        images = collector.collect("/this/does/not/exist")
        
        assert len(images) == 0


class TestPublishers:
    """Test publisher adapters."""
    
    def test_tiktok_not_configured(self):
        """Test TikTok publisher without credentials."""
        publisher = TikTokPublisher()
        
        # Should return not configured
        assert not publisher.is_configured()
        
        with tempfile.NamedTemporaryFile(suffix=".mp4") as tmpfile:
            result = publisher.publish(
                Path(tmpfile.name),
                "Test caption",
                ["#test"]
            )
            
            assert not result.success
            assert "not configured" in result.message.lower() or result.error == "NOT_CONFIGURED"
    
    def test_youtube_not_configured(self):
        """Test YouTube publisher without credentials."""
        publisher = YouTubePublisher()
        
        assert not publisher.is_configured()
    
    def test_facebook_not_configured(self):
        """Test Facebook publisher without credentials."""
        publisher = FacebookPublisher()
        
        assert not publisher.is_configured()


class TestPipeline:
    """Test pipeline orchestration."""
    
    @pytest.fixture
    def pipeline(self):
        """Create test pipeline."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db = AppDatabase(Path(tmpdir) / "test.db")
            provider = LocalMockProvider()
            yield AutoPublishPipeline(db, provider)
    
    def test_create_job(self, pipeline):
        """Test job creation through pipeline."""
        config = {
            "source": "/test/images",
            "topic": "Test Topic",
            "duration": 30
        }
        
        job = pipeline.create_job(config, ["tiktok", "youtube"])
        
        assert job.id is not None
        assert job.status == JobStatus.PENDING
        assert len(job.platforms) == 2
    
    def test_get_job(self, pipeline):
        """Test retrieving a job."""
        config = {"source": "/test"}
        job = pipeline.create_job(config, ["facebook"])
        
        retrieved = pipeline.get_job(job.id)
        
        assert retrieved is not None
        assert retrieved.id == job.id
    
    def test_list_jobs(self, pipeline):
        """Test listing jobs."""
        pipeline.create_job({"source": "/test1"}, ["tiktok"])
        pipeline.create_job({"source": "/test2"}, ["youtube"])
        
        jobs = pipeline.list_jobs()
        
        assert len(jobs) >= 2
    
    def test_retry_failed_job(self, pipeline):
        """Test retrying a failed job."""
        config = {"source": "/test"}
        job = pipeline.create_job(config, ["tiktok"])
        
        # Mark as failed
        job.status = JobStatus.FAILED
        pipeline.store.update(job)
        
        # Retry should reset status
        pipeline.retry_job(job.id)
        
        retrieved = pipeline.get_job(job.id)
        assert retrieved.status == JobStatus.PENDING
    
    def test_cancel_job(self, pipeline):
        """Test cancelling a job."""
        config = {"source": "/test"}
        job = pipeline.create_job(config, ["youtube"])
        
        pipeline.cancel_job(job.id)
        
        retrieved = pipeline.get_job(job.id)
        assert retrieved.status == JobStatus.CANCELLED


    def test_fresh_article_config_drops_previous_article_metadata(self):
        """Next lazy-batch jobs must not reuse another article's upload metadata."""
        previous_config = {
            "lazy_batch_id": "batch-1",
            "lazy_videos_per_account": 3,
            "account_video_index": 0,
            "entry_offset": 0,
            "target_account": {"platform": "youtube", "account_id": "yt-1"},
            "accounts": [{"platform": "youtube", "account_id": "yt-1"}],
            "publish_mode": "schedule",
            "duration": 60,
            "article": {"title": "Old article", "url": "https://example.test/old"},
            "script": {"title": "Old AI title", "caption": "Old AI caption"},
            "title": "Old title",
            "caption": "Old caption",
            "hashtags": "#old",
            "topic": "Old topic",
            "source": "https://feed.example.test/rss",
            "source_name": "OLD SOURCE",
            "render_source_name": "OLD SOURCE / OLD CATEGORY",
            "local_audio_path": "output/media_cache/voices/old.mp3",
            "narration_path": "output/media_cache/voices/old.mp3",
        }

        next_config = AutoPublishPipeline._config_for_fresh_article(previous_config)

        for key in (
            "article",
            "script",
            "title",
            "caption",
            "hashtags",
            "topic",
            "source",
            "source_name",
            "render_source_name",
            "local_audio_path",
            "narration_path",
        ):
            assert key not in next_config
        assert next_config["lazy_batch_id"] == "batch-1"
        assert next_config["lazy_videos_per_account"] == 3
        assert next_config["target_account"]["account_id"] == "yt-1"
        assert next_config["accounts"][0]["account_id"] == "yt-1"
        assert next_config["publish_mode"] == "schedule"
        assert next_config["duration"] == 60

    def test_chained_jobs_overwrite_generated_metadata(self):
        assert AutoPublishPipeline._should_overwrite_generated_metadata(
            {"lazy_parent_job": "job-old", "title": "Old title"}
        )
        assert AutoPublishPipeline._should_overwrite_generated_metadata(
            {"auto_continue_parent": "job-old", "caption": "Old caption"}
        )
        assert not AutoPublishPipeline._should_overwrite_generated_metadata(
            {"title": "Manual title"}
        )

if __name__ == "__main__":
    pytest.main([__file__, "-v"])
