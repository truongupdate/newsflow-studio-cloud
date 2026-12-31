"""Deploy clean engine source + GitHub Actions 24/7 Cloud Worker to a Private GitHub repo.

Never commits secrets, tokens, databases, or heavy binary weights to Git history.
All credentials are encrypted via PyNaCl SealedBox into GitHub Actions Repository Secrets.
"""

from __future__ import annotations

import base64
import fnmatch
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import requests
from nacl import encoding, public

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

SKIP_ANYWHERE_DIRS = {
    ".git",
    ".venv",
    ".pytest_cache",
    ".ruff_cache",
    ".hypothesis",
    ".kiro",
    ".claude",
    ".superpowers",
    ".vscode",
    "__pycache__",
    "node_modules",
}

SKIP_ROOT_DIRS = {
    ".runtime",
    "output",
    "downloads",
    "temp",
    "logs",
    "models",
    "third_party",
    "tests",
    "test_cloak_profile",
    "test_images",
    "pytest_env_root",
    "pytest_tmp_paths",
    "data",
    "tokens",
    "cloud_state",
    "docs",
    "examples",
    "skills",
    "vercel_web",
    "hf_static_web",
}

SKIP_FILE_PATTERNS = (
    "*.pyc",
    "*.pyo",
    "*.db",
    "*.db-wal",
    "*.db-shm",
    "*.sqlite*",
    "*.onnx",
    "*.gguf",
    "*.pt",
    "*.pth",
    "*.mp4",
    "*.wav",
    "*.mp3",
    "*.zip",
    "*.tar*",
    "*.log",
    "*.bak",
    "*.key",
    ".env",
    ".env.*",
)


def _get_github_token(username: str = "Truongdevpy") -> str:
    env_tok = os.getenv("GITHUB_TOKEN", "").strip() or os.getenv("GH_TOKEN", "").strip()
    if env_tok:
        return env_tok
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
    proc = subprocess.run(
        ["git", "credential-manager", "get"],
        input=f"protocol=https\nhost=github.com\nusername={username}\n\n",
        text=True,
        capture_output=True,
        env=env,
        timeout=10,
        check=False,
    )
    cred = dict(line.split("=", 1) for line in proc.stdout.splitlines() if "=" in line)
    tok = cred.get("password", "").strip()
    if not tok:
        raise RuntimeError(f"Could not read GitHub token for {username} from git credential-manager.")
    return tok


def _encrypt_secret(public_key_b64: str, secret_value: str) -> str:
    pub_key = public.PublicKey(public_key_b64.encode("utf-8"), encoding.Base64Encoder())
    sealed = public.SealedBox(pub_key).encrypt(secret_value.encode("utf-8"))
    return base64.b64encode(sealed).decode("utf-8")


def _stage_clean_repo(dest_dir: Path) -> int:
    copied = 0
    for dirpath, dirnames, filenames in os.walk(ROOT_DIR):
        rel_dir = Path(dirpath).relative_to(ROOT_DIR)
        # Keep .github/workflows and internal packages (app/core/models, app_newsflow_legacy/models, etc.)
        is_root = rel_dir == Path(".")
        dirnames[:] = [
            d for d in dirnames
            if d not in SKIP_ANYWHERE_DIRS
            and not (is_root and d in SKIP_ROOT_DIRS)
            and not (is_root and d.startswith(".") and d != ".github")
        ]
        for fname in filenames:
            if any(fnmatch.fnmatch(fname, pat) for pat in SKIP_FILE_PATTERNS):
                continue
            src = Path(dirpath) / fname
            if src.stat().st_size > 15 * 1024 * 1024:
                continue
            dst = dest_dir / rel_dir / fname
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            copied += 1

    # Add minimal .gitignore & placeholder dirs so cloud_worker has clean mounts
    (dest_dir / ".gitignore").write_text(
        ".env\ncloud_state/\ntokens/\ndata/\noutput/\ntemp/\nlogs/\n__pycache__/\n*.pyc\n*.db\n*.mp4\n*.onnx\n",
        encoding="utf-8",
    )
    return copied


def deploy_github_cloud(
    *,
    repo_name: str = "newsflow-studio-cloud",
    owner: str = "truongupdate",
    private: bool = False,
    hf_token: str,
    hf_dataset_repo: str = "tronglamytb/newsflow-cloud-assets",
    gemini_api_key: str = "",
) -> dict[str, Any]:
    gh_token = _get_github_token(owner)
    headers = {
        "Authorization": f"Bearer {gh_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }

    # 1. Create or verify repo
    repo_full = f"{owner}/{repo_name}"
    check = requests.get(f"https://api.github.com/repos/{repo_full}", headers=headers, timeout=15)
    if check.status_code == 404:
        create = requests.post(
            "https://api.github.com/user/repos",
            headers=headers,
            json={
                "name": repo_name,
                "private": private,
                "description": "NewsFlow Studio 24/7 Cloud Auto-Publisher (GitHub Actions + HF Dataset + Vercel UI)",
                "auto_init": False,
            },
            timeout=20,
        )
        if not create.ok:
            raise RuntimeError(f"GitHub create repo failed ({create.status_code}): {create.text[:300]}")
    elif not check.ok:
        raise RuntimeError(f"GitHub check repo failed ({check.status_code}): {check.text[:300]}")

    # 2. Stage clean code (zero secrets!) and force-push main
    with tempfile.TemporaryDirectory(prefix="nf_gh_push_") as tmp:
        stage = Path(tmp) / "repo"
        stage.mkdir(parents=True, exist_ok=True)
        file_count = _stage_clean_repo(stage)

        def _git(*args: str) -> None:
            proc = subprocess.run(
                ["git", *args],
                cwd=str(stage),
                capture_output=True,
                text=True,
                env=dict(os.environ, GIT_TERMINAL_PROMPT="0"),
                timeout=180,
                check=False,
            )
            if proc.returncode != 0:
                safe_err = proc.stderr.replace(gh_token, "***")
                raise RuntimeError(f"git {' '.join(args)} failed: {safe_err[:400]}")

        _git("init", "-b", "main")
        _git("config", "user.name", owner)
        _git("config", "user.email", f"{owner}@users.noreply.github.com")
        _git("add", "-A")
        _git("commit", "-m", "Deploy NewsFlow Studio 24/7 Cloud Worker & Workflow")
        remote_url = f"https://x-access-token:{gh_token}@github.com/{repo_full}.git"
        _git("remote", "add", "origin", remote_url)
        _git("push", "-u", "origin", "main", "--force")

    # 3. Upload encrypted GitHub Actions Repository Secrets
    pk_resp = requests.get(
        f"https://api.github.com/repos/{repo_full}/actions/secrets/public-key",
        headers=headers,
        timeout=15,
    )
    if not pk_resp.ok:
        raise RuntimeError(f"Failed fetching Actions public key ({pk_resp.status_code}): {pk_resp.text[:300]}")
    pk_data = pk_resp.json()
    key_id = pk_data["key_id"]
    key_val = pk_data["key"]

    secrets_to_set = {
        "HF_TOKEN": hf_token.strip(),
        "HF_DATASET_REPO": hf_dataset_repo.strip(),
    }
    if gemini_api_key.strip():
        secrets_to_set["GEMINI_API_KEY"] = gemini_api_key.strip()

    for name, val in secrets_to_set.items():
        put = requests.put(
            f"https://api.github.com/repos/{repo_full}/actions/secrets/{name}",
            headers=headers,
            json={"encrypted_value": _encrypt_secret(key_val, val), "key_id": key_id},
            timeout=15,
        )
        if put.status_code not in (201, 204):
            raise RuntimeError(f"Failed setting secret {name} ({put.status_code}): {put.text[:300]}")

    return {
        "ok": True,
        "repo": repo_full,
        "repo_url": f"https://github.com/{repo_full}",
        "actions_url": f"https://github.com/{repo_full}/actions",
        "private": private,
        "files_pushed": file_count,
        "secrets_set": sorted(secrets_to_set.keys()),
    }


if __name__ == "__main__":
    hf_tok = os.getenv("HF_TOKEN", "").strip()
    if not hf_tok:
        raise SystemExit("Missing HF_TOKEN env var")
    gemini = os.getenv("GEMINI_API_KEY", "").strip()
    if not gemini:
        try:
            from app.core.config import AppConfig

            gemini = (AppConfig.load().secrets.gemini_api_key or "").strip()
        except Exception:
            pass
    res = deploy_github_cloud(
        hf_token=hf_tok,
        hf_dataset_repo=os.getenv("HF_DATASET_REPO", "tronglamytb/newsflow-cloud-assets"),
        gemini_api_key=gemini,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
