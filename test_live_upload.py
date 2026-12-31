"""Live upload test for YouTube + Facebook Reels.

Run: python test_live_upload.py

YouTube: dùng tokens/youtube_<channel_id>.json (Google Credentials format).
Facebook: lấy page_access_token + page_id từ TokenVault (data/reup/.../accounts.json).
TikTok: cookie-based, không upload từ script này (cần Playwright/GUI).
"""
from __future__ import annotations

import io
import sys
import time
from pathlib import Path

# Force UTF-8 stdout — Windows cp1252 chokes on Vietnamese page names like "Một Bữa Cơm".
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", line_buffering=True)
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", line_buffering=True)

VIDEO_DIR = Path(r"C:/Users/truon/Downloads/videotintuc")
TEST_VIDEO = VIDEO_DIR / "Download (1).mp4"

# Stamp every title so reruns don't dedupe / collide across YT/FB/TT.
RUN_STAMP = time.strftime("%Y%m%d-%H%M%S")

YT_TITLE = f"Tin tuc 24h - Test live upload [{RUN_STAMP}]"
YT_DESCRIPTION = (
    "Cap nhat tin tuc moi nhat tu NewsFlow AI.\n"
    "Theo doi de nhan them video.\n\n"
    "#tintuc #news #thoisu"
)
YT_TAGS = ["tintuc", "news", "thoisu", "vietnam", "24h"]
YT_PRIVACY = "unlisted"

FB_MESSAGE = (
    f"Tin tuc 24h hom nay - cap nhat tu NewsFlow AI [{RUN_STAMP}]\n"
    "Theo doi page de xem them video moi.\n\n"
    "#tintuc #news #thoisu #vietnam"
)

TT_CAPTION = f"Tin tuc 24h - test {RUN_STAMP}"
TT_TAGS = ["tintuc", "news", "thoisu", "vietnam"]


def log(prefix: str, msg: str) -> None:
    print(f"[{prefix}] {msg}", flush=True)


def upload_youtube() -> dict:
    log("YT", "=== START YouTube upload ===")
    if not TEST_VIDEO.exists():
        return {"ok": False, "error": f"Video not found: {TEST_VIDEO}"}

    try:
        from google.oauth2.credentials import Credentials
        from google.auth.transport.requests import Request
        from googleapiclient.discovery import build
        from googleapiclient.http import MediaFileUpload
    except ImportError as e:
        return {"ok": False, "error": f"google libs missing: {e}"}

    token_path = Path("tokens/youtube_UCHVkuRIeDnsZFVaY8psHa9Q.json")
    if not token_path.exists():
        return {"ok": False, "error": f"Token not found: {token_path}"}

    log("YT", f"Loading credentials from {token_path}")
    creds = Credentials.from_authorized_user_file(
        str(token_path),
        scopes=[
            "https://www.googleapis.com/auth/youtube.upload",
            "https://www.googleapis.com/auth/youtube.readonly",
        ],
    )

    if not creds.valid:
        if creds.expired and creds.refresh_token:
            log("YT", "Token expired, refreshing...")
            creds.refresh(Request())
            token_path.write_text(creds.to_json(), encoding="utf-8")
            log("YT", "Token refreshed and saved.")
        else:
            return {"ok": False, "error": "Token invalid and no refresh_token"}

    youtube = build("youtube", "v3", credentials=creds)

    log("YT", "Querying channel info to verify auth...")
    channels = youtube.channels().list(part="id,snippet", mine=True).execute()
    items = channels.get("items") or []
    if not items:
        return {"ok": False, "error": "No channels found for this OAuth token"}
    channel = items[0]
    log("YT", f"Authenticated as: {channel['snippet']['title']} ({channel['id']})")

    body = {
        "snippet": {
            "title": YT_TITLE,
            "description": YT_DESCRIPTION,
            "tags": YT_TAGS,
            "categoryId": "25",  # News & Politics
        },
        "status": {
            "privacyStatus": YT_PRIVACY,
            "selfDeclaredMadeForKids": False,
        },
    }

    log("YT", f"Uploading {TEST_VIDEO.name} ({TEST_VIDEO.stat().st_size / 1024 / 1024:.1f} MB)...")
    media = MediaFileUpload(str(TEST_VIDEO), chunksize=8 * 1024 * 1024, resumable=True)
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

    response = None
    last_progress = -1
    while response is None:
        status, response = request.next_chunk()
        if status:
            pct = int(status.progress() * 100)
            if pct != last_progress:
                log("YT", f"Upload progress: {pct}%")
                last_progress = pct

    video_id = response.get("id", "")
    url = f"https://www.youtube.com/watch?v={video_id}"
    log("YT", f"DONE: {url}")
    return {"ok": True, "video_id": video_id, "url": url, "raw": response}


def upload_facebook() -> dict:
    log("FB", "=== START Facebook Reels upload ===")
    if not TEST_VIDEO.exists():
        return {"ok": False, "error": f"Video not found: {TEST_VIDEO}"}

    try:
        from app.core.reup.token_store import TokenVault
    except ImportError as e:
        return {"ok": False, "error": f"Cannot import TokenVault: {e}"}

    vault = TokenVault()
    fb_account = vault.load_account("facebook-reels", "facebook-reels:112735188351119")
    if not fb_account:
        fb_account = vault.load_account("facebook-reels", "default")
    if not fb_account:
        return {"ok": False, "error": "No Facebook account in vault"}

    page_id = fb_account.get("page_id")
    page_token = fb_account.get("page_access_token") or fb_account.get("access_token")
    version = fb_account.get("graph_version", "v20.0")
    if not page_id or not page_token:
        return {"ok": False, "error": "Missing page_id or page_access_token"}

    log("FB", f"Page: {fb_account.get('display_name')} ({page_id})")

    import requests

    log("FB", "Verifying page token...")
    r = requests.get(
        f"https://graph.facebook.com/{version}/{page_id}",
        params={"fields": "id,name", "access_token": page_token},
        timeout=30,
    )
    if r.status_code >= 400:
        return {"ok": False, "error": f"Page auth failed: {r.status_code} {r.text[:300]}"}
    log("FB", f"Auth OK: {r.json()}")

    log("FB", "Phase 1: start upload...")
    r = requests.post(
        f"https://graph.facebook.com/{version}/{page_id}/video_reels",
        data={"upload_phase": "start", "access_token": page_token},
        timeout=30,
    )
    if r.status_code >= 400:
        return {"ok": False, "error": f"start failed: {r.status_code} {r.text[:300]}"}
    start_data = r.json()
    video_id = start_data.get("video_id")
    upload_url = start_data.get("upload_url")
    if not video_id or not upload_url:
        return {"ok": False, "error": f"No video_id/upload_url: {start_data}"}
    log("FB", f"video_id={video_id}")

    log("FB", "Phase 2: upload binary...")
    size = TEST_VIDEO.stat().st_size
    with TEST_VIDEO.open("rb") as fh:
        r = requests.post(
            upload_url,
            headers={
                "Authorization": f"OAuth {page_token}",
                "offset": "0",
                "file_size": str(size),
                "Content-Type": "application/octet-stream",
            },
            data=fh,
            timeout=600,
        )
    if r.status_code >= 400:
        return {"ok": False, "error": f"binary upload failed: {r.status_code} {r.text[:500]}"}
    log("FB", f"Binary uploaded: {r.json()}")

    log("FB", "Phase 3: finish (publish)...")
    r = requests.post(
        f"https://graph.facebook.com/{version}/{page_id}/video_reels",
        data={
            "upload_phase": "finish",
            "video_id": video_id,
            "video_state": "PUBLISHED",
            "description": FB_MESSAGE,
            "title": YT_TITLE,
            "access_token": page_token,
        },
        timeout=60,
    )
    if r.status_code >= 400:
        return {"ok": False, "error": f"finish failed: {r.status_code} {r.text[:500]}"}
    finish_data = r.json()
    url = f"https://www.facebook.com/reel/{video_id}"
    log("FB", f"DONE: {url}")
    return {"ok": True, "video_id": video_id, "url": url, "raw": finish_data}


def upload_tiktok() -> dict:
    log("TT", "=== START TikTok upload (cookie + Playwright via tiktok_uploader) ===")
    if not TEST_VIDEO.exists():
        return {"ok": False, "error": f"Video not found: {TEST_VIDEO}"}

    import sqlite3

    db_path = Path("data/newsflow.db")
    if not db_path.exists():
        return {"ok": False, "error": f"DB not found: {db_path}"}

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT username, display_name, status, cookies_path "
        "FROM tiktok_accounts WHERE status='logged_in' LIMIT 1"
    ).fetchone()
    conn.close()
    if not row:
        return {"ok": False, "error": "No logged_in TikTok account in DB"}

    log("TT", f"Account: {row['username']} ({row['display_name']}) status={row['status']}")

    cookies_path = row["cookies_path"] or ""
    if not cookies_path or not Path(cookies_path).exists():
        return {"ok": False, "error": f"Cookies file missing: {cookies_path}"}
    log("TT", f"Cookies file: {cookies_path}")

    cookie_text = Path(cookies_path).read_text(encoding="utf-8", errors="ignore").strip()
    pairs: list[tuple[str, str]] = []
    for part in cookie_text.replace("\n", ";").split(";"):
        item = part.strip()
        if not item or "=" not in item:
            continue
        name, value = item.split("=", 1)
        pairs.append((name.strip(), value.strip()))
    if not pairs:
        return {"ok": False, "error": "No cookies parsed from cookies file"}
    sessionid = next((v for n, v in pairs if n == "sessionid"), "")
    if not sessionid:
        return {"ok": False, "error": "sessionid cookie not found in cookies file"}
    log("TT", f"Parsed {len(pairs)} cookies; sessionid {sessionid[:8]}***{sessionid[-4:]}")

    # tiktok_uploader passes ``cookies=<path>`` straight to a Netscape parser.
    # Our cookies file is inline ``key=value;key=value`` which fails that parser
    # (browser then redirects to /login and times out). Rewrite it to the
    # Netscape format the lib expects, in a temp file, before calling upload.
    netscape_path = Path("data/.tiktok_cookies_netscape.txt")
    netscape_path.parent.mkdir(parents=True, exist_ok=True)
    expiry = int(time.time()) + 60 * 60 * 24 * 180  # 180 days
    lines = [
        "# Netscape HTTP Cookie File",
        "# Generated by test_live_upload.py",
        "",
    ]
    for name, value in pairs:
        # domain  include_subdomains  path  secure  expiry  name  value
        lines.append(f".tiktok.com\tTRUE\t/\tTRUE\t{expiry}\t{name}\t{value}")
    netscape_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    log("TT", f"Wrote Netscape cookies to {netscape_path}")

    description = f"{TT_CAPTION} {' '.join(f'#{t}' for t in TT_TAGS)}"

    try:
        from tiktok_uploader.upload import upload_video
    except ImportError as exc:
        return {"ok": False, "error": f"tiktok_uploader missing: {exc}"}

    log("TT", f"Uploading {TEST_VIDEO.name} ({TEST_VIDEO.stat().st_size / 1024 / 1024:.1f} MB)...")
    log("TT", f"Caption: {description}")
    try:
        # tiktok_uploader returns a list of *failed* videos. Empty list = success.
        failed = upload_video(
            filename=str(TEST_VIDEO),
            description=description,
            cookies=str(netscape_path),
            sessionid=sessionid,
            browser="chromium",
            headless=False,
        )
    except Exception as exc:
        return {"ok": False, "error": f"upload_video raised: {exc!r}"}

    if failed:
        return {"ok": False, "error": f"Failed videos returned: {failed}"}
    log("TT", "DONE: upload_video returned no failures.")
    return {"ok": True, "url": "https://www.tiktok.com/@" + (row["username"] or ""), "raw": {"failed": failed}}


def main() -> int:
    print("=" * 70)
    print("LIVE UPLOAD TEST - 3 platforms")
    print(f"Video: {TEST_VIDEO}")
    print("=" * 70)

    results: dict[str, dict] = {}

    print()
    results["youtube"] = upload_youtube()

    print()
    results["facebook"] = upload_facebook()

    print()
    results["tiktok"] = upload_tiktok()

    print()
    print("=" * 70)
    print("SUMMARY")
    print("=" * 70)
    for platform, res in results.items():
        if res.get("ok"):
            url = res.get("url") or ("(skipped)" if res.get("skipped") else "")
            print(f"  {platform.upper()}: OK  {url}")
        else:
            print(f"  {platform.upper()}: FAIL  {res.get('error')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
