from __future__ import annotations

import argparse
import getpass
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.core.reup.token_store import TokenVault
from app.core.reup.uploaders import YouTubeUploader


def main() -> int:
    parser = argparse.ArgumentParser(description="Configure Reup platform accounts in the encrypted local TokenVault.")
    sub = parser.add_subparsers(dest="command", required=True)

    list_cmd = sub.add_parser("list", help="List configured accounts.")
    list_cmd.add_argument("--platform", default="", choices=["", "youtube", "tiktok", "facebook-reels"])

    yt = sub.add_parser("save-youtube", help="Save YouTube OAuth client/token fields.")
    yt.add_argument("--account", default="default")
    yt.add_argument("--client-id", default="")
    yt.add_argument("--client-secret", default="")
    yt.add_argument("--refresh-token", default="")
    yt.add_argument("--access-token", default="")

    yt_login = sub.add_parser("login-youtube", help="Open browser and run installed-app OAuth for YouTube.")
    yt_login.add_argument("--account", default="default")
    yt_login.add_argument("--client-id", default="")
    yt_login.add_argument("--client-secret", default="")

    tt = sub.add_parser("save-tiktok", help="Save TikTok Content Posting API or local automation settings.")
    tt.add_argument("--account", default="default")
    tt.add_argument("--access-token", default="")
    tt.add_argument("--mode", default="content_posting_api", choices=["content_posting_api", "local_automation"])
    tt.add_argument("--allow-local-automation", action="store_true")
    tt.add_argument("--cookie-path", default="")
    tt.add_argument("--local-command-json", default="", help='Example: ["python","-m","tiktok_uploader.upload","--video","{video_path}"]')

    fb = sub.add_parser("save-facebook", help="Save Meta Page access token for Facebook Reels.")
    fb.add_argument("--account", default="default")
    fb.add_argument("--page-id", default="")
    fb.add_argument("--page-access-token", default="")
    fb.add_argument("--graph-version", default="v20.0")

    args = parser.parse_args()
    vault = TokenVault()

    if args.command == "list":
        platforms = [args.platform] if args.platform else ["youtube", "tiktok", "facebook-reels"]
        for platform in platforms:
            print(f"{platform}: {', '.join(vault.list_accounts(platform)) or '(none)'}")
        print(f"vault={vault.path}")
        return 0

    if args.command == "save-youtube":
        client_id = args.client_id or input("YouTube client_id: ").strip()
        client_secret = args.client_secret or getpass.getpass("YouTube client_secret: ")
        payload = {
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": args.refresh_token,
            "access_token": args.access_token,
            "expires_at": 0,
        }
        vault.save_account("youtube", args.account, payload)
        print(f"Saved youtube/{args.account} to {vault.path}")
        return 0

    if args.command == "login-youtube":
        current = vault.load_account("youtube", args.account)
        current["client_id"] = args.client_id or current.get("client_id") or input("YouTube client_id: ").strip()
        current["client_secret"] = args.client_secret or current.get("client_secret") or getpass.getpass("YouTube client_secret: ")
        vault.save_account("youtube", args.account, current)
        result = YouTubeUploader(vault, account_id=args.account).login()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if args.command == "save-tiktok":
        payload = {
            "access_token": args.access_token or getpass.getpass("TikTok user access_token: "),
            "mode": args.mode,
            "allow_local_automation": bool(args.allow_local_automation),
            "cookie_path": args.cookie_path,
            "local_command": json.loads(args.local_command_json) if args.local_command_json else [],
        }
        vault.save_account("tiktok", args.account, payload)
        print(f"Saved tiktok/{args.account} to {vault.path}")
        return 0

    if args.command == "save-facebook":
        payload = {
            "page_id": args.page_id or input("Meta Page ID: ").strip(),
            "page_access_token": args.page_access_token or getpass.getpass("Meta Page access token: "),
            "graph_version": args.graph_version,
        }
        vault.save_account("facebook-reels", args.account, payload)
        print(f"Saved facebook-reels/{args.account} to {vault.path}")
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
