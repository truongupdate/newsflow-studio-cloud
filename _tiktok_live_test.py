"""Live TikTok scheduled upload test using the same TikTokPublisher Auto Publish uses."""
from __future__ import annotations

import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    stream=sys.stdout,
)

from app.services.auto_publish.publishers import TikTokPublisher

VIDEO = Path(r"C:\Users\truon\Downloads\CV\project14_AInews\output\videos\6444b8a7_20260619_150606.mp4")
CAPTION = "Test hen gio TikTok - NewsFlow"
HASHTAGS = ["test", "newsflow"]
ACCOUNT_ID = "user1579812674530"  # ACC1 username from data/newsflow.db
VN_TZ = timezone(timedelta(hours=7))


def main() -> int:
    if not VIDEO.exists():
        print(f"VIDEO not found: {VIDEO}")
        return 2

    schedule_time = datetime.now(VN_TZ) + timedelta(minutes=90)
    pub = TikTokPublisher(account_id=ACCOUNT_ID)
    print(f"username: {pub.username}")
    print(f"cookies_path: {pub.cookies_path}")
    print(f"has_browser_session: {pub._has_browser_session()}")
    print(f"is_configured: {pub.is_configured()}")
    print(f"video: {VIDEO}")
    print(f"schedule_time: {schedule_time.isoformat()}")

    if not pub.is_configured():
        print("Account not configured.")
        return 3

    print("Launching browser uploader...")
    result = pub.publish(
        VIDEO,
        CAPTION,
        HASHTAGS,
        title=CAPTION,
        schedule_time=schedule_time,
    )
    print(f"success={result.success} message={result.message} url={result.url}")
    return 0 if result.success else 1


if __name__ == "__main__":
    raise SystemExit(main())