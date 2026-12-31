"""Full E2E test: RSS feed -> crawl -> script -> render -> publish.

Runs through every step of the pipeline using the real wiring:
- collectors.RssCollector pulls a real article + images from VnExpress
- ScriptGenerator builds a script (LocalMockProvider here, swap for OpenAI/Gemini in prod)
- VideoRenderer encodes the slideshow with FFmpeg
- Publishers.YouTubePublisher uses tokens/youtube_*.json from the YouTube manager tab

Set RUN_PUBLISH=1 to actually upload to YouTube. Default just renders + reports.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

# Force UTF-8 stdout on Windows so Vietnamese article titles print cleanly.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

sys.path.insert(0, str(Path(__file__).parent))

from app.core.database import AppDatabase
from app.providers.local_provider import LocalMockProvider
from app.services.auto_publish.account_loader import (
    load_facebook_credentials,
    load_tiktok_credentials,
    load_youtube_credentials,
)
from app.services.auto_publish.pipeline import AutoPublishPipeline


def banner(text: str) -> None:
    print()
    print("=" * 70)
    print(text)
    print("=" * 70)


def show_managed_accounts() -> None:
    banner("MANAGED ACCOUNTS (loaded from vault + tokens/)")
    yt = load_youtube_credentials()
    fb = load_facebook_credentials()
    tt = load_tiktok_credentials()
    print(f"  YouTube  : configured={bool(yt)}  channel={yt.get('channel_id', '-')}  "
          f"creds={Path(yt.get('credentials_path','-')).name if yt.get('credentials_path') else '-'}")
    print(f"  Facebook : configured={bool(fb)}  page_id={fb.get('page_id', '-')}")
    print(f"  TikTok   : configured={bool(tt)}  open_id={tt.get('open_id', '-')}")


def main() -> None:
    show_managed_accounts()

    rss_url = "https://vnexpress.net/rss/tin-moi-nhat.rss"
    auto_publish = os.environ.get("RUN_PUBLISH", "").strip() in ("1", "true", "yes")
    platforms = ["youtube"]  # only one connected for now

    banner(f"PIPELINE  source={rss_url}  auto_publish={auto_publish}")

    db = AppDatabase()
    pipeline = AutoPublishPipeline(db, ai_provider=LocalMockProvider())

    job = pipeline.create_job(
        config={
            "source": rss_url,
            "duration": 15,
            "aspect_ratio": "9:16",
            "auto_publish": auto_publish,
            "dry_run": not auto_publish,
            "hashtags": "#shorts #news #vietnam",
        },
        platforms=platforms,
    )
    print(f"[*] Job: {job.id} status={job.status.value}")

    pipeline.start_job(job.id, background=False)

    final = pipeline.get_job(job.id)
    print()
    print(f"[RESULT] status   = {final.status.value}")
    print(f"         progress = {final.progress}%")
    print(f"         video    = {final.output_path}")
    print(f"         url      = {final.video_url}")
    print(f"         error    = {final.error_log}")

    article = (final.config or {}).get("article") or {}
    if article:
        print()
        print("  Article picked from RSS:")
        print(f"    title  : {article.get('title','')[:80]}")
        print(f"    source : {article.get('source_url','')}")
        print(f"    body   : {(article.get('body') or '')[:120]}...")

    if final.output_path and Path(final.output_path).exists():
        size = Path(final.output_path).stat().st_size / 1024
        print(f"\n[OK] Rendered: {size:.1f} KB")
    if final.video_url:
        print(f"[OK] Posted at: {final.video_url}")


if __name__ == "__main__":
    main()
