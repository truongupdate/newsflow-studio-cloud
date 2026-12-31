"""Autonomous 24/7 Cloud Worker for GitHub Actions (4 vCPU / 16 GB RAM).

Pulls offline Vietnamese Ban Mai TTS model + encrypted private state from Hugging Face
Private Dataset (HF_DATASET_REPO), applies any social/settings overrides saved from the
live Vercel Web Dashboard, renders Major-Media Fast-Cut videos, publishes to Facebook,
YouTube, and TikTok (headless Chromium / OAuth), and syncs rendered MP4s + logs back to
the private HF Dataset.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

# Configure portable Linux cloud environment BEFORE importing app modules
CLOUD_STATE_DIR = ROOT_DIR / "cloud_state"
os.environ.setdefault("AI_VIDEO_FACTORY_HOME", str(CLOUD_STATE_DIR))
os.environ.setdefault("NGHITTS_ENABLED", "1")
os.environ.setdefault("NGHITTS_MODE", "local")
os.environ.setdefault("NGHITTS_MODEL_DIR", str(ROOT_DIR / "third_party/nghitts/public/tts-model/vi"))
os.environ.setdefault("TIKTOK_HEADLESS", "1")
os.environ.setdefault("TIKTOK_BROWSER", "chromium")

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("cloud_worker")


def _bool_env(name: str, default: bool = False) -> bool:
    val = os.getenv(name, "").strip().lower()
    if not val:
        return default
    return val in {"1", "true", "yes", "on"}


def _download_hf_file(api: Any, repo_id: str, remote_path: str, local_dest: Path) -> bool:
    from huggingface_hub import hf_hub_download

    try:
        cached = hf_hub_download(
            repo_id=repo_id,
            repo_type="dataset",
            filename=remote_path,
            token=api.token,
        )
        local_dest.parent.mkdir(parents=True, exist_ok=True)
        local_dest.write_bytes(Path(cached).read_bytes())
        return True
    except Exception as exc:
        logger.info("HF optional file %s not downloaded: %s", remote_path, exc)
        return False


def _sync_from_hf(api: Any, repo_id: str) -> dict[str, Any]:
    """Hydrate voice model, private state bundle, video index, and pending UI overrides."""
    # 1. Voice model (skip download if restored by Actions cache)
    voice_dir = ROOT_DIR / "third_party/nghitts/public/tts-model/vi"
    for fname in ("banmai.onnx", "banmai.onnx.json"):
        target = voice_dir / fname
        if not target.is_file() or target.stat().st_size < 1000:
            logger.info("Downloading voice asset %s from %s...", fname, repo_id)
            _download_hf_file(api, repo_id, f"voice/{fname}", target)

    # 2. Portable state archive (.secret.key, config.json, TokenVault, tokens/, data/newsflow.db)
    with tempfile.TemporaryDirectory(prefix="nf_pull_") as tmp:
        archive = Path(tmp) / "cloud_state.tar.gz"
        if _download_hf_file(api, repo_id, "state/cloud_state.tar.gz", archive):
            with tarfile.open(archive, "r:gz") as tar:
                members = [
                    m for m in tar.getmembers()
                    if not m.name.startswith("/") and ".." not in Path(m.name).parts
                ]
                tar.extractall(ROOT_DIR, members=members)
            logger.info("Restored %d private state files from HF Dataset.", len(members))

        # 3. Existing videos index
        index_data: dict[str, Any] = {"videos": []}
        idx_file = Path(tmp) / "index.json"
        if _download_hf_file(api, repo_id, "videos/index.json", idx_file):
            try:
                parsed = json.loads(idx_file.read_text(encoding="utf-8"))
                if isinstance(parsed, dict) and isinstance(parsed.get("videos"), list):
                    index_data = parsed
            except Exception:
                pass

        # 4. Pending UI overrides (tokens/settings updated from Vercel Web Dashboard)
        overrides: dict[str, Any] = {}
        ov_file = Path(tmp) / "social_overrides.json"
        if _download_hf_file(api, repo_id, "state/social_overrides.json", ov_file):
            try:
                parsed_ov = json.loads(ov_file.read_text(encoding="utf-8"))
                if isinstance(parsed_ov, dict):
                    overrides = parsed_ov
            except Exception:
                pass

    return {"index": index_data, "overrides": overrides}


def _apply_overrides(overrides: dict[str, Any]) -> bool:
    """Apply social tokens/toggles/settings written by the live Vercel Web Dashboard."""
    if not overrides:
        return False

    from app.services.auto_publish.settings_store import AutoPublishSettings, AutoPublishSettingsStore
    from app.services.auto_publish.social_hub import (
        connect_facebook_pages,
        connect_tiktok_account,
        connect_youtube_token,
        toggle_account_autopublish,
    )

    changed = False
    for fb in overrides.get("facebook_connects") or []:
        if isinstance(fb, dict) and fb.get("access_token"):
            try:
                connect_facebook_pages(
                    access_token=str(fb["access_token"]),
                    page_id=str(fb.get("page_id") or ""),
                    display_name=str(fb.get("display_name") or ""),
                    auto_enable=bool(fb.get("auto_enable", True)),
                )
                changed = True
            except Exception as exc:
                logger.warning("Failed applying FB override: %s", exc)

    for yt in overrides.get("youtube_connects") or []:
        if isinstance(yt, dict) and yt.get("token_json"):
            try:
                connect_youtube_token(
                    token_json=str(yt["token_json"]),
                    channel_id=str(yt.get("channel_id") or ""),
                    display_name=str(yt.get("display_name") or ""),
                    auto_enable=bool(yt.get("auto_enable", True)),
                )
                changed = True
            except Exception as exc:
                logger.warning("Failed applying YT override: %s", exc)

    for tt in overrides.get("tiktok_connects") or []:
        if isinstance(tt, dict) and tt.get("username"):
            try:
                connect_tiktok_account(
                    username=str(tt["username"]),
                    mode=str(tt.get("mode") or "cookie"),
                    access_token=str(tt.get("access_token") or ""),
                    session_json=str(tt.get("session_json") or ""),
                    proxy=str(tt.get("proxy") or ""),
                    auto_enable=bool(tt.get("auto_enable", True)),
                )
                changed = True
            except Exception as exc:
                logger.warning("Failed applying TikTok override: %s", exc)

    for tog in overrides.get("toggles") or []:
        if isinstance(tog, dict) and tog.get("platform") and tog.get("account_id"):
            try:
                toggle_account_autopublish(
                    str(tog["platform"]),
                    str(tog["account_id"]),
                    str(tog.get("display_name") or ""),
                    bool(tog.get("enabled", True)),
                )
                changed = True
            except Exception as exc:
                logger.warning("Failed applying toggle override: %s", exc)

    settings_patch = overrides.get("settings")
    if isinstance(settings_patch, dict) and settings_patch:
        try:
            store = AutoPublishSettingsStore()
            current = store.load().to_dict()
            for sec in ("news_sources", "crawl", "script", "video", "schedule", "proxy"):
                if isinstance(settings_patch.get(sec), dict):
                    merged = dict(current.get(sec) or {})
                    merged.update(settings_patch[sec])
                    current[sec] = merged
            store.save(AutoPublishSettings.from_dict(current))
            changed = True
        except Exception as exc:
            logger.warning("Failed applying settings override: %s", exc)

    api_keys = overrides.get("api_keys")
    if isinstance(api_keys, dict) and api_keys:
        try:
            from app.core.config import AppConfig

            cfg = AppConfig.load()
            secret_fields = (
                ("gemini_api_key", "GEMINI_API_KEY"),
                ("groq_api_key", "GROQ_API_KEY"),
                ("openai_api_key", "OPENAI_API_KEY"),
                ("openai_compatible_api_key", "OPENAI_COMPATIBLE_API_KEY"),
                ("custom_ai_api_key", "CUSTOM_AI_API_KEY"),
            )
            for attr, env_name in secret_fields:
                val = str(api_keys.get(attr) or "").strip()
                if val:
                    setattr(cfg.secrets, attr, val)
                    os.environ[env_name] = val
                    changed = True
            for cfg_attr in ("ai_provider", "openai_compatible_base_url", "openai_compatible_model"):
                val = str(api_keys.get(cfg_attr) or "").strip()
                if val:
                    setattr(cfg, cfg_attr, val)
                    changed = True
            for env_only, env_key in (("gemini_model", "GEMINI_MODEL"), ("groq_model", "GROQ_MODEL")):
                val = str(api_keys.get(env_only) or "").strip()
                if val:
                    os.environ[env_key] = val
            if changed:
                cfg.save()
        except Exception as exc:
            logger.warning("Failed applying api_keys override: %s", exc)

    return changed


def _repack_and_push_state(api: Any, repo_id: str, clear_overrides: bool) -> None:
    """Persist updated TokenVault/DB/settings back into HF Private Dataset."""
    from scripts.sync_cloud_assets import build_state_archive

    with tempfile.TemporaryDirectory(prefix="nf_push_state_") as tmp:
        archive = Path(tmp) / "cloud_state.tar.gz"
        build_state_archive(archive)
        api.upload_file(
            path_or_fileobj=str(archive),
            path_in_repo="state/cloud_state.tar.gz",
            repo_id=repo_id,
            repo_type="dataset",
            commit_message="Persist updated cloud state",
        )
    if clear_overrides:
        api.upload_file(
            path_or_fileobj=json.dumps({"applied_at": datetime.now(timezone.utc).isoformat()}, indent=2).encode("utf-8"),
            path_in_repo="state/social_overrides.json",
            repo_id=repo_id,
            repo_type="dataset",
            commit_message="Clear applied social overrides",
        )


def _push_social_status(api: Any, repo_id: str, *, run_live_verify: bool = False) -> dict[str, Any]:
    from app.services.auto_publish.social_hub import list_all_social_accounts, verify_all_accounts

    accounts = list_all_social_accounts()
    live_checks: list[dict[str, Any]] = []
    if run_live_verify:
        try:
            live_checks = verify_all_accounts()
            check_map = {(c["platform"], c["account_id"]): c for c in live_checks}
            for plat, items in accounts.items():
                for acc in items:
                    chk = check_map.get((plat, acc["account_id"]))
                    if chk:
                        acc["live_ok"] = bool(chk.get("ok"))
                        acc["live_detail"] = str(chk.get("detail") or "")
        except Exception as exc:
            logger.warning("verify_all_accounts failed: %s", exc)

    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "accounts": accounts,
        "live_checks": live_checks,
    }
    api.upload_file(
        path_or_fileobj=json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"),
        path_in_repo="state/social_status.json",
        repo_id=repo_id,
        repo_type="dataset",
        commit_message="Update cloud social account status",
    )

    # Also publish sanitized config status (never plaintext secrets) so Web UI reflects configured APIs & settings
    try:
        from app.core.config import AppConfig
        from app.services.auto_publish.settings_store import AutoPublishSettingsStore

        cfg = AppConfig.load()
        public_cfg = {
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "ai_provider": getattr(cfg, "ai_provider", "auto"),
            "openai_compatible_base_url": getattr(cfg, "openai_compatible_base_url", ""),
            "openai_compatible_model": getattr(cfg, "openai_compatible_model", ""),
            "keys_configured": {
                "gemini": bool(os.getenv("GEMINI_API_KEY", "").strip() or cfg.secrets.gemini_api_key),
                "groq": bool(os.getenv("GROQ_API_KEY", "").strip() or cfg.secrets.groq_api_key),
                "openai": bool(os.getenv("OPENAI_API_KEY", "").strip() or cfg.secrets.openai_api_key),
                "openai_compatible": bool(cfg.secrets.openai_compatible_api_key),
            },
            "settings": AutoPublishSettingsStore().load().to_dict(),
        }
        api.upload_file(
            path_or_fileobj=json.dumps(public_cfg, ensure_ascii=False, indent=2).encode("utf-8"),
            path_in_repo="state/cloud_config_public.json",
            repo_id=repo_id,
            repo_type="dataset",
            commit_message="Sync sanitized cloud config status",
        )
    except Exception as exc:
        logger.debug("Skipped cloud_config_public sync: %s", exc)

    return payload


def _delete_hf_video(api: Any, repo_id: str, filename: str) -> bool:
    safe_name = Path(filename).name
    if not safe_name:
        return False
    try:
        api.delete_file(
            path_in_repo=f"videos/{safe_name}",
            repo_id=repo_id,
            repo_type="dataset",
            commit_message=f"Auto-delete video {safe_name}",
        )
        return True
    except Exception as exc:
        logger.info("HF delete skipped for videos/%s: %s", safe_name, exc)
        return False


def cleanup_expired_videos(
    videos_list: list[dict[str, Any]],
    *,
    delete_after_hours: float,
    now: datetime | None = None,
    on_delete: Any | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Remove video entries older than ``delete_after_hours`` and invoke ``on_delete``."""
    if delete_after_hours <= 0:
        return list(videos_list), 0
    ref_now = now or datetime.now(timezone.utc)
    cutoff_seconds = float(delete_after_hours) * 3600.0
    kept: list[dict[str, Any]] = []
    removed = 0
    for item in videos_list:
        raw_ts = str(item.get("created_at") or "").strip()
        expired = False
        if raw_ts:
            try:
                dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                if (ref_now - dt).total_seconds() >= cutoff_seconds:
                    expired = True
            except Exception:
                expired = False
        if expired:
            if on_delete is not None:
                on_delete(item)
            removed += 1
        else:
            kept.append(item)
    return kept, removed


def _resolve_cleanup_policy() -> tuple[bool, float]:
    from app.services.auto_publish.settings_store import AutoPublishSettingsStore

    del_after_pub = _bool_env("CLOUD_DELETE_AFTER_PUBLISH", False)
    del_after_hours = 0.0
    try:
        sch = (AutoPublishSettingsStore().load().to_dict().get("schedule") or {})
        if not del_after_pub:
            del_after_pub = bool(sch.get("delete_after_publish", False))
        raw_h = sch.get("delete_after_hours")
        if raw_h is not None and str(raw_h).strip() != "":
            del_after_hours = max(0.0, float(raw_h))
    except Exception:
        pass
    env_h = os.getenv("CLOUD_DELETE_AFTER_HOURS", "").strip()
    if env_h:
        try:
            del_after_hours = max(0.0, float(env_h))
        except ValueError:
            pass
    return del_after_pub, del_after_hours


def _resolve_publish_targets(raw_targets_json: str, auto_publish: bool) -> list[dict[str, str]]:
    if raw_targets_json.strip():
        try:
            parsed = json.loads(raw_targets_json)
            if isinstance(parsed, list):
                return [
                    {"platform": str(x["platform"]), "account_id": str(x["account_id"])}
                    for x in parsed
                    if isinstance(x, dict) and x.get("platform") and x.get("account_id")
                ]
        except Exception as exc:
            logger.warning("Invalid PUBLISH_TARGETS_JSON: %s", exc)

    if not auto_publish:
        return []

    from app.services.auto_publish.social_hub import list_all_social_accounts

    all_social = list_all_social_accounts()
    targets: list[dict[str, str]] = []
    for plat in ("youtube", "facebook", "tiktok"):
        for acc in all_social.get(plat, []):
            if acc.get("enabled") and acc.get("has_credentials"):
                targets.append({"platform": plat, "account_id": acc["account_id"]})
    return targets


def main() -> int:
    from huggingface_hub import HfApi

    hf_token = os.getenv("HF_TOKEN", "").strip()
    dataset_repo = os.getenv("HF_DATASET_REPO", "tronglamytb/newsflow-cloud-assets").strip()
    if not hf_token:
        logger.error("Missing HF_TOKEN secret.")
        return 1

    api = HfApi(token=hf_token)
    hydrated = _sync_from_hf(api, dataset_repo)
    index_data = hydrated["index"]
    overrides_applied = _apply_overrides(hydrated["overrides"])

    mode = (os.getenv("CLOUD_MODE") or "auto_batch").strip().lower()
    dry_run = _bool_env("CLOUD_DRY_RUN", False)
    auto_publish = _bool_env("CLOUD_AUTO_PUBLISH", mode == "auto_batch")
    extra_opts: dict[str, Any] = {}
    raw_opts = (os.getenv("CLOUD_OPTIONS_JSON") or "").strip()
    if raw_opts:
        try:
            parsed_opts = json.loads(raw_opts)
            if isinstance(parsed_opts, dict):
                extra_opts = parsed_opts
        except Exception:
            pass
    accent_color = str(extra_opts.get("accent_color") or os.getenv("CLOUD_ACCENT_COLOR") or "#C02746").strip() or "#C02746"
    channel_label = str(extra_opts.get("channel_label") or os.getenv("CLOUD_CHANNEL_LABEL") or "TIN NÓNG 24H").strip() or "TIN NÓNG 24H"
    voice = str(extra_opts.get("voice") or os.getenv("CLOUD_TTS_VOICE") or "nghitts:banmai").strip() or "nghitts:banmai"
    count = max(1, min(5, int(os.getenv("CLOUD_COUNT") or "1")))
    article_url = (os.getenv("CLOUD_ARTICLE_URL") or "").strip()
    article_title = (os.getenv("CLOUD_ARTICLE_TITLE") or "").strip()
    existing_filename = (os.getenv("CLOUD_EXISTING_FILENAME") or "").strip()
    raw_targets = os.getenv("CLOUD_PUBLISH_TARGETS_JSON") or ""

    logger.info("Cloud Worker started: mode=%s count=%d voice=%s auto_publish=%s dry_run=%s", mode, count, voice, auto_publish, dry_run)

    # Refresh live 9-outlet VN radar snapshot for the Web Dashboard
    try:
        from app.services.auto_publish.editorial_radar import scan_trending_articles as _scan_radar

        radar_articles = [a.to_dict() for a in _scan_radar(limit=18)]
        api.upload_file(
            path_or_fileobj=json.dumps(
                {
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                    "count": len(radar_articles),
                    "articles": radar_articles,
                },
                ensure_ascii=False,
                indent=2,
            ).encode("utf-8"),
            path_in_repo="state/radar.json",
            repo_id=dataset_repo,
            repo_type="dataset",
            commit_message="Refresh 9-outlet VN radar snapshot",
        )
    except Exception as exc:
        logger.warning("Radar snapshot refresh skipped: %s", exc)

    if mode == "refresh_radar":
        if overrides_applied:
            _repack_and_push_state(api, dataset_repo, clear_overrides=True)
        return 0

    if mode == "verify_social":
        if overrides_applied:
            _repack_and_push_state(api, dataset_repo, clear_overrides=True)
        status = _push_social_status(api, dataset_repo, run_live_verify=True)
        logger.info("Verified social accounts: %d checks", len(status.get("live_checks") or []))
        return 0

    del_after_pub, del_after_hours = _resolve_cleanup_policy()

    if mode == "publish_existing":
        if not existing_filename:
            logger.error("publish_existing requires CLOUD_EXISTING_FILENAME")
            return 1
        targets = _resolve_publish_targets(raw_targets, auto_publish=True)
        if not targets:
            logger.error("No publish targets resolved for publish_existing")
            return 1
        from app.services.auto_publish.social_hub import publish_video_to_accounts

        with tempfile.TemporaryDirectory(prefix="nf_pub_") as tmp:
            local_mp4 = Path(tmp) / Path(existing_filename).name
            if not _download_hf_file(api, dataset_repo, f"videos/{local_mp4.name}", local_mp4):
                logger.error("Video not found in HF Dataset: videos/%s", local_mp4.name)
                return 1
            caption = article_title or local_mp4.stem
            results = publish_video_to_accounts(
                video_path=local_mp4,
                title=caption,
                caption=caption,
                hashtags=["tintuc", "tinnong", "shorts", "reels"],
                targets=targets,
                dry_run=dry_run,
            )
            logger.info("Publish results: %s", json.dumps(results, ensure_ascii=False))
            any_ok = any(r.get("success") for r in results)
            if del_after_pub and any_ok and not dry_run:
                _delete_hf_video(api, dataset_repo, local_mp4.name)
                index_data["videos"] = [v for v in index_data.get("videos", []) if v.get("filename") != local_mp4.name]
                logger.info("Auto-deleted %s after successful publish.", local_mp4.name)
            else:
                for entry in index_data.get("videos", []):
                    if entry.get("filename") == local_mp4.name:
                        entry.setdefault("publish_results", []).extend(results)
            if del_after_hours > 0:
                cleaned, rem_cnt = cleanup_expired_videos(
                    index_data.get("videos", []),
                    delete_after_hours=del_after_hours,
                    on_delete=lambda item: _delete_hf_video(api, dataset_repo, str(item.get("filename") or "")),
                )
                index_data["videos"] = cleaned
                if rem_cnt:
                    logger.info("Auto-deleted %d expired video(s) (>%.1fh).", rem_cnt, del_after_hours)
            index_data["updated_at"] = datetime.now(timezone.utc).isoformat()
            api.upload_file(
                path_or_fileobj=json.dumps(index_data, ensure_ascii=False, indent=2).encode("utf-8"),
                path_in_repo="videos/index.json",
                repo_id=dataset_repo,
                repo_type="dataset",
                commit_message=f"Record publish results for {local_mp4.name}",
            )
        if overrides_applied:
            _repack_and_push_state(api, dataset_repo, clear_overrides=True)
        return 0

    # Default: render_single / render_batch / auto_batch
    from app.services.auto_publish.editorial_radar import scan_trending_articles
    from app.services.auto_publish.quick_video_maker import generate_major_media_video
    from app.services.auto_publish.social_hub import publish_video_to_accounts

    already_urls = {str(v.get("article_url") or "").strip() for v in index_data.get("videos", []) if v.get("article_url")}
    jobs_to_render: list[tuple[str, dict[str, Any] | None]] = []
    if article_url:
        hint = {"url": article_url, "title": article_title} if article_title else None
        jobs_to_render.append((article_url, hint))
    else:
        candidates = scan_trending_articles(limit=max(16, count * 3))
        fresh = [a for a in candidates if a.url not in already_urls and a.image_url] or [a for a in candidates if a.image_url] or candidates
        for art in fresh[:count]:
            jobs_to_render.append((art.url, art.to_dict()))

    if not jobs_to_render:
        logger.error("Radar returned zero articles to render.")
        return 1

    targets = _resolve_publish_targets(raw_targets, auto_publish=auto_publish)
    logger.info("Resolved %d video job(s) and %d social publish target(s).", len(jobs_to_render), len(targets))

    videos_list: list[dict[str, Any]] = list(index_data.get("videos") or [])
    for idx, (url, hint) in enumerate(jobs_to_render, start=1):
        logger.info("[%d/%d] Rendering %s ...", idx, len(jobs_to_render), (hint or {}).get("title") or url)
        res = generate_major_media_video(
            article_url=url,
            article_hint=hint,
            voice=voice,
            accent_color=accent_color,
            channel_label=channel_label,
            scene_cut_seconds=2.4,
            voice_speed=100,
            target_seconds=36,
        )
        local_mp4 = Path(res["path"])
        remote_mp4 = f"videos/{local_mp4.name}"

        pub_results: list[dict[str, Any]] = []
        if targets:
            pub_results = publish_video_to_accounts(
                video_path=local_mp4,
                title=res.get("title") or local_mp4.stem,
                caption=res.get("title") or local_mp4.stem,
                hashtags=["tintuc", "tinnong", "shorts", "reels"],
                targets=targets,
                dry_run=dry_run,
            )
            logger.info("Published %s -> %s", local_mp4.name, json.dumps(pub_results, ensure_ascii=False))

        any_ok = any(r.get("success") for r in pub_results)
        if del_after_pub and any_ok and not dry_run:
            local_mp4.unlink(missing_ok=True)
            local_mp4.with_suffix(".meta.json").unlink(missing_ok=True)
            logger.info("Auto-deleted %s after publish (skipped HF upload).", local_mp4.name)
            continue

        api.upload_file(
            path_or_fileobj=str(local_mp4),
            path_in_repo=remote_mp4,
            repo_id=dataset_repo,
            repo_type="dataset",
            commit_message=f"Cloud render: {local_mp4.name}",
        )
        logger.info("Uploaded %s (%.2f MB) to HF Dataset.", remote_mp4, res.get("size_mb", 0))

        videos_list.insert(
            0,
            {
                "filename": local_mp4.name,
                "remote_path": remote_mp4,
                "title": res.get("title") or local_mp4.stem,
                "source": res.get("source") or "NewsFlow Cloud",
                "article_url": res.get("article_url") or url,
                "duration_seconds": res.get("duration_seconds") or 0,
                "size_mb": res.get("size_mb") or 0,
                "voice": voice,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "publish_results": pub_results,
            },
        )

    if del_after_hours > 0:
        videos_list, expired_cnt = cleanup_expired_videos(
            videos_list,
            delete_after_hours=del_after_hours,
            on_delete=lambda item: _delete_hf_video(api, dataset_repo, str(item.get("filename") or "")),
        )
        if expired_cnt:
            logger.info("Auto-deleted %d expired cloud video(s) (>%.1fh).", expired_cnt, del_after_hours)

    index_data = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "last_mode": mode,
        "videos": videos_list[:50],
    }
    api.upload_file(
        path_or_fileobj=json.dumps(index_data, ensure_ascii=False, indent=2).encode("utf-8"),
        path_in_repo="videos/index.json",
        repo_id=dataset_repo,
        repo_type="dataset",
        commit_message=f"Update cloud videos index ({mode})",
    )

    if overrides_applied:
        _repack_and_push_state(api, dataset_repo, clear_overrides=True)
    _push_social_status(api, dataset_repo, run_live_verify=False)
    logger.info("Cloud Worker finished cleanly.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
