"""Example usage of Auto Publish Pipeline."""

from pathlib import Path
from app.services.auto_publish.orchestrator import AutoPublishOrchestrator

# Initialize orchestrator
cache_dir = Path("data/auto_publish_cache")
webhook_url = "https://discord.com/api/webhooks/YOUR_WEBHOOK_ID/YOUR_TOKEN"  # Optional

orchestrator = AutoPublishOrchestrator(
    cache_dir=cache_dir,
    webhook_url=webhook_url  # Or set AUTOPUBLISH_WEBHOOK_URL env var
)

# Start the scheduler
orchestrator.start()

# Create a job: Post from r/funny to TikTok every day at 2 PM
orchestrator.create_job(
    job_id="funny_to_tiktok_daily",
    subreddit="funny",
    platforms=["tiktok"],
    schedule={
        "type": "cron",
        "hour": 14,
        "minute": 0
    },
    scrape_config={
        "sort": "top",
        "time_filter": "day",
        "limit": 3,
        "min_score": 100
    }
)

# Create another job: Post from r/aww to multiple platforms every 6 hours
orchestrator.create_job(
    job_id="aww_multi_platform",
    subreddit="aww",
    platforms=["tiktok", "youtube", "facebook"],
    schedule={
        "type": "interval",
        "hours": 6
    },
    scrape_config={
        "sort": "hot",
        "limit": 5,
        "min_score": 50
    }
)

# List all jobs
jobs = orchestrator.get_all_jobs()
for job in jobs:
    print(f"Job: {job['id']}")
    print(f"  Subreddit: r/{job['subreddit']}")
    print(f"  Platforms: {', '.join(job['platforms'])}")
    print(f"  Next run: {job['next_run']}")
    print()

# Run a job immediately (for testing)
# orchestrator.run_job_now("funny_to_tiktok_daily")

# Pause a job
# orchestrator.pause_job("funny_to_tiktok_daily")

# Resume a job
# orchestrator.resume_job("funny_to_tiktok_daily")

# Delete a job
# orchestrator.delete_job("funny_to_tiktok_daily")

# Keep the scheduler running
try:
    import time
    while True:
        time.sleep(1)
except KeyboardInterrupt:
    print("\nShutting down...")
    orchestrator.shutdown()
