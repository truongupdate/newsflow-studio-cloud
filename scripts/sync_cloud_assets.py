"""Sync offline voice model, private state bundle, and initial videos to HF Private Dataset.

Requires env vars:
    HF_TOKEN          - Hugging Face Write Token
    HF_DATASET_REPO   - e.g. tronglamytb/newsflow-cloud-assets (must be private)
"""

from __future__ import annotations

import json
import os
import sys
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from huggingface_hub import HfApi

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def build_state_archive(dest_tar_gz: Path) -> list[str]:
    """Pack portable AI_VIDEO_FACTORY_HOME + tokens/ + data/newsflow.db into tar.gz."""
    from app.core.config import USER_HOME
    from deploy_hf import PORTABLE_STATE_RELATIVE_FILES

    included: list[str] = []
    with tarfile.open(dest_tar_gz, "w:gz") as tar:
        src_home = Path(USER_HOME)
        for rel in PORTABLE_STATE_RELATIVE_FILES:
            src = src_home / rel
            if src.is_file():
                tar.add(src, arcname=f"cloud_state/{rel}")
                included.append(f"cloud_state/{rel}")

        tokens_dir = ROOT_DIR / "tokens"
        if tokens_dir.is_dir():
            for path in sorted(tokens_dir.glob("youtube_*.json")):
                if path.is_file():
                    tar.add(path, arcname=f"tokens/{path.name}")
                    included.append(f"tokens/{path.name}")

        for rel in ("data/newsflow.db", "data/voice_clones.json", "data/.tiktok_cookies_netscape.txt"):
            src = ROOT_DIR / rel
            if src.is_file():
                tar.add(src, arcname=rel)
                included.append(rel)

        voice_clones_dir = ROOT_DIR / "data" / "voice_clones"
        if voice_clones_dir.is_dir():
            for path in sorted(voice_clones_dir.rglob("*")):
                if path.is_file():
                    rel_vc = path.relative_to(ROOT_DIR).as_posix()
                    tar.add(path, arcname=rel_vc)
                    included.append(rel_vc)
    return included


def sync_all(*, token: str, dataset_repo: str) -> dict[str, Any]:
    api = HfApi(token=token)
    api.create_repo(repo_id=dataset_repo, repo_type="dataset", private=True, exist_ok=True)
    info = api.repo_info(repo_id=dataset_repo, repo_type="dataset")
    if not getattr(info, "private", False):
        raise ValueError(f"Refusing to upload private credentials to non-private dataset: {dataset_repo}")

    uploaded: list[str] = []

    # 1. Offline NGHI-TTS Ban Mai model (~60.6 MB)
    voice_files = [
        (ROOT_DIR / "third_party/nghitts/public/tts-model/vi/banmai.onnx", "voice/banmai.onnx"),
        (ROOT_DIR / "third_party/nghitts/public/tts-model/vi/banmai.onnx.json", "voice/banmai.onnx.json"),
    ]
    existing_remote = set(api.list_repo_files(repo_id=dataset_repo, repo_type="dataset"))
    for local_path, remote_path in voice_files:
        if local_path.is_file() and remote_path not in existing_remote:
            api.upload_file(
                path_or_fileobj=str(local_path),
                path_in_repo=remote_path,
                repo_id=dataset_repo,
                repo_type="dataset",
                commit_message=f"Upload offline voice asset {local_path.name}",
            )
            uploaded.append(remote_path)

    # 2. Portable state bundle (strictly private dataset)
    with tempfile.TemporaryDirectory(prefix="nf_state_sync_") as tmp:
        archive = Path(tmp) / "cloud_state.tar.gz"
        included = build_state_archive(archive)
        api.upload_file(
            path_or_fileobj=str(archive),
            path_in_repo="state/cloud_state.tar.gz",
            repo_id=dataset_repo,
            repo_type="dataset",
            commit_message="Sync portable encrypted cloud state bundle",
        )
        uploaded.append("state/cloud_state.tar.gz")

    # 3. Initial social status snapshot
    from app.services.auto_publish.social_hub import list_all_social_accounts

    social_snapshot = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "accounts": list_all_social_accounts(),
    }
    api.upload_file(
        path_or_fileobj=json.dumps(social_snapshot, ensure_ascii=False, indent=2).encode("utf-8"),
        path_in_repo="state/social_status.json",
        repo_id=dataset_repo,
        repo_type="dataset",
        commit_message="Update initial social accounts status snapshot",
    )
    uploaded.append("state/social_status.json")

    # 4. Upload up to 3 latest local rendered demo MP4s + videos/index.json
    from app.services.auto_publish.quick_video_maker import list_rendered_videos

    videos = list_rendered_videos(limit=5)[:3]
    index_entries: list[dict[str, Any]] = []
    for item in videos:
        local_mp4 = Path(item["path"])
        fname = item["filename"]
        remote_mp4 = f"videos/{fname}"
        if local_mp4.is_file() and remote_mp4 not in existing_remote:
            api.upload_file(
                path_or_fileobj=str(local_mp4),
                path_in_repo=remote_mp4,
                repo_id=dataset_repo,
                repo_type="dataset",
                commit_message=f"Upload rendered video {fname}",
            )
            uploaded.append(remote_mp4)
        index_entries.append(
            {
                "filename": fname,
                "remote_path": remote_mp4,
                "title": item.get("title") or fname,
                "source": item.get("source") or "NewsFlow Studio",
                "duration_seconds": item.get("duration_seconds") or 0,
                "size_mb": item.get("size_mb") or round(local_mp4.stat().st_size / 1048576, 2),
                "created_at": item.get("created_at") or datetime.now(timezone.utc).isoformat(),
                "publish_results": [],
            }
        )

    api.upload_file(
        path_or_fileobj=json.dumps(
            {"updated_at": datetime.now(timezone.utc).isoformat(), "videos": index_entries},
            ensure_ascii=False,
            indent=2,
        ).encode("utf-8"),
        path_in_repo="videos/index.json",
        repo_id=dataset_repo,
        repo_type="dataset",
        commit_message="Initialize cloud video index",
    )
    uploaded.append("videos/index.json")

    return {"ok": True, "dataset_repo": dataset_repo, "state_items": len(included), "uploaded": uploaded}


if __name__ == "__main__":
    tok = os.environ.get("HF_TOKEN", "").strip()
    repo = os.environ.get("HF_DATASET_REPO", "tronglamytb/newsflow-cloud-assets").strip()
    if not tok:
        raise SystemExit("Missing HF_TOKEN env var")
    res = sync_all(token=tok, dataset_repo=repo)
    print(json.dumps(res, ensure_ascii=False, indent=2))
