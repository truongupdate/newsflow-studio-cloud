"""One-command deployer for Hugging Face Spaces (Free 2 vCPU / 16GB RAM Docker).

Supports true PC-off 24/7 execution:
  - Bundles offline NGHI-TTS Ban Mai voice model (~60.6 MB) for zero-403 Vietnamese TTS
  - Generates required Hugging Face Docker Space README.md (sdk: docker, app_port: 7860)
  - Installs headless Chromium Playwright in Docker for TikTok cookie posting
  - When private=True (default) and sync_state=True, syncs portable AI_VIDEO_FACTORY_HOME
    state (.secret.key, config.json, TokenVault accounts.json, OAuth client config) into
    /cloud_state so all saved settings and social sessions survive PC shutdown.

Usage:
    python deploy_hf.py --token hf_xxx --space-name news-autopublish-cloud
or set HF_TOKEN env var and run:
    python deploy_hf.py
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent

IGNORE_PATTERNS = [
    ".git/**",
    ".venv/**",
    ".runtime/**",
    ".pytest_cache/**",
    ".ruff_cache/**",
    ".hypothesis/**",
    ".kiro/**",
    ".claude/**",
    ".superpowers/**",
    ".vscode/**",
    "**/__pycache__/**",
    "**/*.pyc",
    "output/**",
    "downloads/**",
    "temp/**",
    "logs/**",
    "models/**",
    "third_party/**",
    "tests/**",
    "test_cloak_profile/**",
    "test_images/**",
    "pytest_env_root/**",
    "pytest_tmp_paths/**",
    "data/tiktok_profiles/**",
    "data/voice_clones/**",
    "data/*.backup_*",
    "docs/**",
    "examples/**",
    "skills/**",
    "*.gguf",
    "*.pt",
    "*.pth",
    "*.onnx",
    "*.mp4",
    "*.wav",
    "*.mp3",
    "*.zip",
    "*.log",
    "*.bak",
    "*.db-wal",
    "*.db-shm",
    ".env",
]

NGHITTS_CLOUD_VOICE_FILES = (
    "third_party/nghitts/public/tts-model/vi/banmai.onnx",
    "third_party/nghitts/public/tts-model/vi/banmai.onnx.json",
)

PORTABLE_STATE_RELATIVE_FILES = (
    ".secret.key",
    "config.json",
    "accounts/oauth_credentials.json",
    "reup/user_data/accounts.json",
)


def build_space_readme(
    *,
    title: str = "NewsFlow Studio Cloud",
    short_description: str = "24/7 Vietnamese Newsroom Auto-Video & Multi-Platform Publisher (YT/FB/TikTok)",
) -> str:
    """Return Hugging Face Spaces Docker README.md with required YAML metadata."""
    clean_title = (title or "NewsFlow Studio Cloud").replace("\n", " ").strip()
    clean_desc = (short_description or "").replace("\n", " ").strip()[:60]
    return (
        "---\n"
        f"title: {clean_title}\n"
        "emoji: 🎬\n"
        "colorFrom: red\n"
        "colorTo: indigo\n"
        "sdk: docker\n"
        "app_port: 7860\n"
        f"short_description: {clean_desc}\n"
        "---\n\n"
        "# NewsFlow Studio Cloud (24/7 Auto-Publisher)\n\n"
        "- Web Dashboard port: `7860`\n"
        "- Health keep-alive endpoint: `/health`\n"
        "- Offline Vietnamese TTS: `nghitts:banmai`\n"
        "- Platforms: YouTube Shorts, Facebook Reels/Videos, TikTok (Headless Chromium / OAuth)\n"
    )


def stage_cloud_state_bundle(
    dest_dir: Path,
    *,
    private: bool,
    user_home: Path | None = None,
) -> list[str]:
    """Copy portable config and encrypted social vault files into a staging directory.

    Refuses to run when ``private=False`` so secrets/tokens can never leak into a
    Public Hugging Face Space.
    """
    if not private:
        raise ValueError("Bảo mật: Không được phép đồng bộ cloud_state/token lên Public Space (bắt buộc private=True).")

    if user_home is None:
        from app.core.config import USER_HOME

        src_home = Path(USER_HOME)
    else:
        src_home = Path(user_home)

    dest_dir.mkdir(parents=True, exist_ok=True)
    staged: list[str] = []
    for rel in PORTABLE_STATE_RELATIVE_FILES:
        src = src_home / rel
        if not src.is_file():
            continue
        dst = dest_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        staged.append(rel)
    return staged


def deploy_to_huggingface_space(
    *,
    token: str,
    space_name: str = "news-autopublish-cloud",
    private: bool = True,
    gemini_api_key: str = "",
    cloud_tts_voice: str = "nghitts:banmai",
    interval_minutes: int = 120,
    admin_token: str = "",
    sync_state: bool = True,
) -> dict[str, Any]:
    from huggingface_hub import HfApi

    clean_token = (token or "").strip()
    if not clean_token:
        raise ValueError("Thiếu Hugging Face Write Token (bắt đầu bằng hf_...).")

    if sync_state and not private:
        raise ValueError("Không thể đồng bộ config/token MXH khi Space ở chế độ Public. Hãy để Private.")

    api = HfApi(token=clean_token)
    user_info = api.whoami()
    username = str(user_info.get("name") or "").strip()
    if not username:
        raise RuntimeError("Không xác định được tài khoản Hugging Face từ token.")

    repo_id = space_name if "/" in space_name else f"{username}/{space_name}"
    api.create_repo(
        repo_id=repo_id,
        repo_type="space",
        space_sdk="docker",
        private=private,
        exist_ok=True,
    )

    # 1. Upload lightweight source tree (excludes .venv, heavy models, backups, outputs)
    api.upload_folder(
        folder_path=str(ROOT_DIR),
        repo_id=repo_id,
        repo_type="space",
        ignore_patterns=IGNORE_PATTERNS,
        commit_message="Deploy NewsFlow Studio Cloud Web Tool",
    )

    # 2. Promote Dockerfile.cloud -> Space root Dockerfile
    dockerfile_cloud = ROOT_DIR / "Dockerfile.cloud"
    if not dockerfile_cloud.exists():
        raise FileNotFoundError(f"Missing {dockerfile_cloud}")
    api.upload_file(
        path_or_fileobj=str(dockerfile_cloud),
        path_in_repo="Dockerfile",
        repo_id=repo_id,
        repo_type="space",
        commit_message="Set Space root Dockerfile from Dockerfile.cloud",
    )

    # 3. Upload required HF Spaces README.md with sdk: docker & app_port: 7860
    readme_bytes = build_space_readme(title=repo_id.split("/", 1)[-1]).encode("utf-8")
    api.upload_file(
        path_or_fileobj=readme_bytes,
        path_in_repo="README.md",
        repo_id=repo_id,
        repo_type="space",
        commit_message="Configure Hugging Face Docker Space metadata (port 7860)",
    )

    # 4. Upload offline Vietnamese NGHI-TTS Ban Mai model (~60.6 MB) so Cloud TTS never hits Edge 403
    uploaded_voice_files: list[str] = []
    for rel in NGHITTS_CLOUD_VOICE_FILES:
        local_file = ROOT_DIR / rel
        if local_file.is_file():
            api.upload_file(
                path_or_fileobj=str(local_file),
                path_in_repo=rel,
                repo_id=repo_id,
                repo_type="space",
                commit_message=f"Bundle offline TTS voice asset {local_file.name}",
            )
            uploaded_voice_files.append(rel)

    # 5. Strictly for Private Spaces: sync portable AI_VIDEO_FACTORY_HOME config & encrypted tokens
    staged_state_files: list[str] = []
    if sync_state and private:
        with tempfile.TemporaryDirectory(prefix="hf_cloud_state_") as tmp:
            stage_root = Path(tmp) / "cloud_state"
            staged_state_files = stage_cloud_state_bundle(stage_root, private=True)
            if staged_state_files:
                api.upload_folder(
                    folder_path=str(stage_root),
                    path_in_repo="cloud_state",
                    repo_id=repo_id,
                    repo_type="space",
                    commit_message="Sync portable AI_VIDEO_FACTORY_HOME state (private)",
                )

    # 6. Push runtime secrets & variables
    if gemini_api_key.strip():
        api.add_space_secret(repo_id=repo_id, key="GEMINI_API_KEY", value=gemini_api_key.strip())
    if admin_token.strip():
        api.add_space_secret(repo_id=repo_id, key="CLOUD_ADMIN_TOKEN", value=admin_token.strip())

    variables = {
        "AI_VIDEO_FACTORY_HOME": "/app/cloud_state",
        "NGHITTS_ENABLED": "1",
        "NGHITTS_MODE": "local",
        "CLOUD_TTS_VOICE": cloud_tts_voice or "nghitts:banmai",
        "CLOUD_INTERVAL_MINUTES": str(max(15, int(interval_minutes))),
        "CLOUD_RENDER_CONCURRENCY": "2",
        "AUTO_START_ON_BOOT": "1",
        "TIKTOK_HEADLESS": "1",
        "TIKTOK_BROWSER": "chromium",
    }
    for key, val in variables.items():
        api.add_space_variable(repo_id=repo_id, key=key, value=val)

    slug_user = username.lower().replace("_", "-")
    slug_space = repo_id.split("/", 1)[1].lower().replace("_", "-")
    space_url = f"https://huggingface.co/spaces/{repo_id}"
    live_url = f"https://{slug_user}-{slug_space}.hf.space"
    return {
        "ok": True,
        "repo_id": repo_id,
        "space_url": space_url,
        "live_url": live_url,
        "health_ping_url": f"{live_url}/health",
        "private": private,
        "uploaded_voice_files": uploaded_voice_files,
        "synced_state_files": staged_state_files,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Deploy project14_AInews to Hugging Face Spaces (Free Docker)")
    parser.add_argument("--token", default=os.getenv("HF_TOKEN", ""), help="Hugging Face Write Token (hf_...)")
    parser.add_argument("--space-name", default=os.getenv("HF_SPACE_NAME", "news-autopublish-cloud"))
    parser.add_argument("--public", action="store_true", help="Make Space public (disables state/token sync)")
    parser.add_argument("--no-sync-state", action="store_true", help="Skip syncing local config/vault into /cloud_state")
    parser.add_argument("--gemini-key", default=os.getenv("GEMINI_API_KEY", ""))
    parser.add_argument("--voice", default=os.getenv("CLOUD_TTS_VOICE", "nghitts:banmai"))
    parser.add_argument("--interval", type=int, default=int(os.getenv("CLOUD_INTERVAL_MINUTES", "120")))
    parser.add_argument("--admin-token", default=os.getenv("CLOUD_ADMIN_TOKEN", ""))
    args = parser.parse_args()

    # Fall back to configured AppConfig Gemini key if not passed via CLI
    gemini_key = args.gemini_key
    if not gemini_key:
        try:
            from app.core.config import AppConfig

            gemini_key = AppConfig.load().secrets.gemini_api_key or ""
        except Exception:
            pass

    private = not args.public
    result = deploy_to_huggingface_space(
        token=args.token,
        space_name=args.space_name,
        private=private,
        gemini_api_key=gemini_key,
        cloud_tts_voice=args.voice,
        interval_minutes=args.interval,
        admin_token=args.admin_token,
        sync_state=(private and not args.no_sync_state),
    )
    print("DEPLOY SUCCESS:")
    for k, v in result.items():
        print(f"  {k}: {v}")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"DEPLOY FAILED: {exc}", file=sys.stderr)
        sys.exit(1)
