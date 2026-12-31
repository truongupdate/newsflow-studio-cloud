# Auto-Publish Pipeline - Production Ready

## 🚀 Features

### ✅ Real Reddit Scraper (PRAW)
- Scrape top posts from any subreddit
- Filter by score, time, sort method
- Automatic image download

### ✅ Scheduled Publishing (APScheduler)
- Cron schedules (e.g., "every day at 2 PM")
- Interval schedules (e.g., "every 6 hours")
- Pause/resume/delete jobs

### ✅ Multi-Platform Publishers
- **TikTok** (via TikTok API)
- **YouTube** (via YouTube Data API)
- **Facebook** (via Graph API)

### ✅ Webhook Notifications
- Discord/Slack integration
- Job status updates
- Publish success/failure alerts

### ✅ Auto-Retry with Exponential Backoff
- Automatic retry on failures
- Exponential backoff (1s, 2s, 4s, ...)
- Configurable max retries

### ✅ UI Dashboard (CustomTkinter)
- Create/manage jobs
- View active jobs
- Run jobs manually
- Configure API credentials

---

## 📦 Installation

```bash
pip install praw APScheduler customtkinter requests
```

---

## 🔐 Configuration

### 1. Reddit API
Get credentials from: https://www.reddit.com/prefs/apps

```bash
export REDDIT_CLIENT_ID="your_client_id"
export REDDIT_CLIENT_SECRET="your_client_secret"
export REDDIT_USER_AGENT="AutoPublishBot/1.0"
```

### 2. TikTok API
Apply for access: https://developers.tiktok.com/

```bash
export TIKTOK_ACCESS_TOKEN="your_access_token"
```

### 3. YouTube API
Setup OAuth2: https://console.cloud.google.com/

```bash
export YOUTUBE_CREDENTIALS_PATH="/path/to/credentials.json"
```

### 4. Facebook Graph API
Get Page token: https://developers.facebook.com/

```bash
export FACEBOOK_ACCESS_TOKEN="your_page_token"
export FACEBOOK_PAGE_ID="your_page_id"
```

### 5. Webhook (Optional)
```bash
export AUTOPUBLISH_WEBHOOK_URL="https://discord.com/api/webhooks/..."
```

---

## 🎯 Usage

### Programmatic Usage

```python
from pathlib import Path
from app.services.auto_publish.orchestrator import AutoPublishOrchestrator

# Initialize
orchestrator = AutoPublishOrchestrator(
    cache_dir=Path("data/auto_publish_cache"),
    webhook_url="https://discord.com/api/webhooks/..."
)
orchestrator.start()

# Create job
orchestrator.create_job(
    job_id="funny_to_tiktok",
    subreddit="funny",
    platforms=["tiktok"],
    schedule={"type": "cron", "hour": 14, "minute": 0},
    scrape_config={
        "sort": "top",
        "time_filter": "day",
        "limit": 3,
        "min_score": 100
    }
)

# Run job now (for testing)
orchestrator.run_job_now("funny_to_tiktok")

# Get all jobs
jobs = orchestrator.get_all_jobs()
print(jobs)
```

### UI Dashboard

```python
from app.ui.reddit_auto_publish_tab import RedditAutoPublishTab
import customtkinter as ctk

app = ctk.CTk()
tab = RedditAutoPublishTab(app)
tab.pack(fill="both", expand=True)
app.mainloop()
```

---

## 📋 Architecture

```
AutoPublishOrchestrator
├── RedditScraper (PRAW)
│   └── Scrape images from subreddits
├── APScheduler
│   └── Manage cron/interval jobs
├── PublisherFactory
│   ├── TikTokPublisher
│   ├── YouTubePublisher
│   └── FacebookPublisher
├── WebhookNotifier
│   └── Send Discord/Slack notifications
└── RetryMechanism
    └── Exponential backoff retry
```

---

## 🧪 Testing

### Test Reddit Scraper
```python
from pathlib import Path
from app.services.auto_publish.reddit_scraper import RedditScraper

scraper = RedditScraper()
results = scraper.scrape(
    subreddit="funny",
    output_dir=Path("test_output"),
    sort="top",
    time_filter="day",
    limit=5
)
print(f"Downloaded {len(results)} images")
```

### Test Publisher
```python
from pathlib import Path
from app.services.publishers.tiktok import TikTokPublisher

publisher = TikTokPublisher()
success = publisher.publish(
    media_path=Path("test.jpg"),
    caption="Test post"
)
print(f"Published: {success}")
```

---

## 📊 Job Configuration Examples

### Daily Posts at 2 PM
```python
schedule = {
    "type": "cron",
    "hour": 14,
    "minute": 0
}
```

### Every 6 Hours
```python
schedule = {
    "type": "interval",
    "hours": 6
}
```

### Monday/Wednesday/Friday at 10 AM
```python
schedule = {
    "type": "cron",
    "hour": 10,
    "minute": 0,
    "day_of_week": "mon,wed,fri"
}
```

---

## 🔧 Advanced

### Custom Retry Logic
```python
from app.services.auto_publish.retry import retry_with_backoff

@retry_with_backoff(max_retries=5, initial_delay=3.0)
def upload_video(path):
    # Your upload logic
    pass
```

### Custom Webhook Format
```python
from app.services.auto_publish.webhook import WebhookNotifier

webhook = WebhookNotifier("https://your-webhook.com")
webhook.notify_job_completed("job_id", items_published=5, platforms=["tiktok"])
```

---

## 🐛 Troubleshooting

### Reddit API 401 Unauthorized
- Check `REDDIT_CLIENT_ID` and `REDDIT_CLIENT_SECRET`
- Verify app type is "script" at reddit.com/prefs/apps

### TikTok API Not Working
- TikTok Content Posting API requires approval
- Apply at developers.tiktok.com
- For testing, publishers will log "[SIMULATED]" messages

### Scheduler Not Running
- Ensure `orchestrator.start()` is called
- Check logs for scheduler errors
- Verify schedule syntax (hour 0-23, minute 0-59)

---

## 📝 TODO / Next Steps

- [ ] Add Instagram publisher
- [ ] Add Twitter/X publisher
- [ ] Implement job persistence (save to DB)
- [ ] Add job history/analytics
- [ ] Video download support (not just images)
- [ ] AI caption generation
- [ ] Content moderation filter

---

## 📄 License

MIT
