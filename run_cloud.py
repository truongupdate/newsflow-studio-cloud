"""Headless 24/7 Cloud Web Tool, Multi-Video Queue & Social Hub Runner.

Serves the Apple iOS/iPadOS HIG Newsroom Web UI on $PORT (default 7860) with:
  - GET  /                         : Native iOS-style Web UI
  - GET  /health, /api/status      : Health ping (cron-job.org keep-alive), KPI stats, queue & logs
  - GET/POST /api/settings         : Read/save AutoPublishSettingsStore (synced with desktop app)
  - GET  /api/radar                : Live scan & viral-rank single-story articles across 9 VN outlets
  - POST /api/render-sample        : Enqueue 1 Major-Media Fast-Cut video into Multi-Video Queue
  - POST /api/render-batch         : Enqueue N videos in parallel (selected articles OR auto top-N)
  - POST /api/render-queue/clear   : Clear finished items from Multi-Video Queue
  - GET  /api/videos               : List rendered MP4 clips in output/videos
  - GET  /videos/<filename>        : Stream / download MP4 with HTTP Range (206) seeking support
  - GET  /api/social/accounts      : Unified YouTube, Facebook, TikTok accounts & credential status
  - POST /api/social/verify        : Live API / session health check for a specific account
  - POST /api/social/connect/facebook | youtube | tiktok : Connect / sync channels & pages
  - POST /api/social/toggle        : Enable / disable an account for Auto Publish
  - POST /api/social/publish-video : Publish any rendered MP4 directly to selected YT/FB/TikTok accounts
  - POST /trigger, /api/stop, /api/clear-jobs : Auto-Publish pipeline controls
  - POST /api/deploy-hf            : 1-click deploy directly to a Private Hugging Face Space
"""

from __future__ import annotations

import json
import logging
import os
import signal
import sys
import threading
import time
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

load_dotenv(ROOT_DIR / ".env")

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("cloud_runner")

from app.services.auto_publish.editorial_radar import scan_trending_articles  # noqa: E402
from app.services.auto_publish.pipeline import AutoPublishPipeline  # noqa: E402
from app.services.auto_publish.quick_video_maker import (  # noqa: E402
    generate_major_media_video,
    list_rendered_videos,
)
from app.services.auto_publish.settings_store import (  # noqa: E402
    AutoPublishSettings,
    AutoPublishSettingsStore,
)
from app.services.auto_publish.shared_render_service import get_video_studio_output_dir  # noqa: E402
from app.services.auto_publish.social_hub import (  # noqa: E402
    connect_facebook_pages,
    connect_tiktok_account,
    connect_youtube_token,
    list_all_social_accounts,
    publish_video_to_accounts,
    start_oauth_browser_login,
    toggle_account_autopublish,
    verify_account_live,
    verify_all_accounts,
)
from app.ui._auto_publish_backend import get_auto_publish_pipeline  # noqa: E402
from app.web.cloud_dashboard import DASHBOARD_HTML  # noqa: E402
from app_newsflow_legacy.services.account_video_profile import profile_key  # noqa: E402


def _normalize_platform(platform: Any) -> str:
    text = str(platform or "").strip().lower()
    if text == "facebook-reels":
        return "facebook"
    return text if text in {"youtube", "facebook", "tiktok"} else ""


def _build_account_targets(schedule: dict[str, Any]) -> list[dict[str, Any]]:
    raw = schedule.get("accounts") if isinstance(schedule, dict) else None
    if not isinstance(raw, list):
        return []
    order = {"youtube": 0, "facebook": 1, "tiktok": 2}
    targets: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        platform = _normalize_platform(entry.get("platform"))
        if not platform:
            continue
        account_id = str(
            entry.get("account_id") or entry.get("public_id") or entry.get("id") or ""
        ).strip()
        if not account_id:
            continue
        key = (platform, account_id)
        if key in seen:
            continue
        seen.add(key)
        targets.append(
            {
                "platform": platform,
                "account_id": account_id,
                "id": str(entry.get("id") or account_id).strip() or account_id,
                "display_name": entry.get("display_name") or "",
                "public_id": entry.get("public_id") or "",
                "group": entry.get("group") or "",
            }
        )
    targets.sort(
        key=lambda a: (order.get(a["platform"], 99), a.get("display_name") or a["account_id"])
    )
    return targets


class CloudRunner:
    def __init__(self) -> None:
        self.started_at = datetime.now(timezone.utc)
        self.interval_minutes = max(15, int(os.getenv("CLOUD_INTERVAL_MINUTES", "120")))
        self.render_concurrency = max(1, min(3, int(os.getenv("CLOUD_RENDER_CONCURRENCY", "2"))))
        self.lock = threading.Lock()
        self.queue_lock = threading.Lock()
        self.render_pool = ThreadPoolExecutor(
            max_workers=self.render_concurrency,
            thread_name_prefix="multi-video",
        )
        self.render_queue: list[dict[str, Any]] = []
        self.last_run_at: str | None = None
        self.last_error: str | None = None
        self.last_created_jobs: list[str] = []
        self.activity_log: deque[str] = deque(maxlen=80)
        self.scheduler = BackgroundScheduler()
        self.pipeline: AutoPublishPipeline | None = None
        self.log(f"NewsFlow Studio Cloud Web UI khởi động (đa luồng render: {self.render_concurrency}).")

    def log(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.activity_log.append(f"[{stamp}] {message}")
        logger.info(message)

    def _get_pipeline(self) -> AutoPublishPipeline:
        if self.pipeline is None:
            self.pipeline = get_auto_publish_pipeline(force_refresh=True)
        return self.pipeline

    def _all_jobs(self, limit: int = 80) -> list[Any]:
        try:
            return self._get_pipeline().store.get_all(limit=limit)
        except Exception:
            return []

    def _active_jobs_count(self) -> int:
        active_states = {"pending", "scraping", "analyzing", "writing_script", "rendering", "posting"}
        return sum(
            1
            for job in self._all_jobs(limit=50)
            if str(getattr(getattr(job, "status", ""), "value", getattr(job, "status", ""))).lower()
            in active_states
        )

    def _enqueue_single_video(self, item_cfg: dict[str, Any]) -> dict[str, Any]:
        task_id = uuid.uuid4().hex[:8]
        hint = item_cfg.get("article_hint") if isinstance(item_cfg.get("article_hint"), dict) else None
        title = (hint or {}).get("title") or item_cfg.get("article_url") or f"Top Viral #{task_id[:4]}"
        record: dict[str, Any] = {
            "id": task_id,
            "title": str(title),
            "source": str((hint or {}).get("source") or "Radar Auto"),
            "article_url": str(item_cfg.get("article_url") or ""),
            "status": "queued",
            "note": "Đang chờ slot render...",
            "result": None,
            "publish_results": [],
            "error": None,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        with self.queue_lock:
            self.render_queue.insert(0, record)
            if len(self.render_queue) > 40:
                self.render_queue = self.render_queue[:40]

        def _update(**fields: Any) -> None:
            with self.queue_lock:
                record.update(fields)
                record["updated_at"] = datetime.now(timezone.utc).isoformat()

        def _worker() -> None:
            try:
                _update(status="rendering", note="Đang trích xuất bài, viết kịch bản AI & render Fast-Cut...")
                self.log(f"[Queue {task_id}] Bắt đầu render: {record['title']}")
                res = generate_major_media_video(
                    article_url=str(item_cfg.get("article_url") or ""),
                    article_hint=hint,
                    voice=str(item_cfg.get("voice") or ""),
                    accent_color=str(item_cfg.get("accent_color") or "#C02746"),
                    channel_label=str(item_cfg.get("channel_label") or "TIN NÓNG 24H"),
                    scene_cut_seconds=float(item_cfg.get("scene_cut_seconds") or 2.4),
                    voice_speed=int(item_cfg.get("voice_speed") or 100),
                    target_seconds=int(item_cfg.get("target_seconds") or 36),
                )
                _update(
                    title=res.get("title") or record["title"],
                    source=res.get("source") or record["source"],
                    result=res,
                    note=f"Xong {res['filename']} ({res['duration_seconds']}s · {res['size_mb']} MB)",
                )
                self.log(f"[Queue {task_id}] Render xong: {res['filename']} ({res['size_mb']} MB)")

                # Optional auto-publish to enabled/chosen social accounts right after render
                pub_targets = item_cfg.get("publish_targets") or []
                if item_cfg.get("auto_publish_after_render") and not pub_targets:
                    all_social = list_all_social_accounts()
                    for plat in ("youtube", "facebook", "tiktok"):
                        for acc in all_social.get(plat, []):
                            if acc.get("enabled") and acc.get("has_credentials"):
                                pub_targets.append({"platform": plat, "account_id": acc["account_id"]})

                if pub_targets:
                    _update(status="publishing", note=f"Đang đăng lên {len(pub_targets)} kênh MXH...")
                    pub_res = publish_video_to_accounts(
                        video_path=Path(res["path"]),
                        title=res.get("title") or record["title"],
                        caption=res.get("title") or record["title"],
                        hashtags=["tintuc", "tinnong", "shorts", "reels"],
                        targets=pub_targets,
                        dry_run=bool(item_cfg.get("dry_run", False)),
                    )
                    ok_cnt = sum(1 for r in pub_res if r.get("success"))
                    del_note = ""
                    try:
                        sch = AutoPublishSettingsStore().load().to_dict().get("schedule") or {}
                        if ok_cnt > 0 and not item_cfg.get("dry_run") and sch.get("delete_after_publish"):
                            p_mp4 = Path(res["path"])
                            p_mp4.unlink(missing_ok=True)
                            p_mp4.with_suffix(".meta.json").unlink(missing_ok=True)
                            del_note = " · Đã tự xóa file MP4"
                    except Exception:
                        pass
                    _update(
                        status="done",
                        publish_results=pub_res,
                        note=f"Đã render + đăng thành công {ok_cnt}/{len(pub_res)} kênh{del_note}",
                    )
                    self.log(f"[Queue {task_id}] Đăng MXH xong: {ok_cnt}/{len(pub_res)} kênh thành công.")
                else:
                    _update(status="done")
            except Exception as exc:
                logger.exception("Multi-video worker failed (%s)", task_id)
                _update(status="failed", error=str(exc), note=f"Lỗi: {exc}")
                self.log(f"[Queue {task_id}] Lỗi render: {exc}")

        self.render_pool.submit(_worker)
        return dict(record)

    def enqueue_batch(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Enqueue 1 or N videos (from explicit articles list OR auto-picked Top-N viral radar)."""
        raw_articles = payload.get("articles")
        count = max(1, min(10, int(payload.get("count") or 1)))
        common = {
            "voice": str(payload.get("voice") or ""),
            "accent_color": str(payload.get("accent_color") or "#C02746"),
            "channel_label": str(payload.get("channel_label") or "TIN NÓNG 24H"),
            "scene_cut_seconds": float(payload.get("scene_cut_seconds") or 2.4),
            "voice_speed": int(payload.get("voice_speed") or 100),
            "target_seconds": int(payload.get("target_seconds") or 36),
            "auto_publish_after_render": bool(payload.get("auto_publish_after_render", False)),
            "publish_targets": payload.get("publish_targets") or [],
            "dry_run": bool(payload.get("dry_run", False)),
        }

        tasks: list[dict[str, Any]] = []
        if isinstance(raw_articles, list) and raw_articles:
            for art in raw_articles[:10]:
                if not isinstance(art, dict):
                    continue
                cfg = dict(common)
                cfg["article_url"] = str(art.get("url") or art.get("article_url") or "")
                cfg["article_hint"] = art
                tasks.append(self._enqueue_single_video(cfg))
        elif payload.get("article_url"):
            cfg = dict(common)
            cfg["article_url"] = str(payload.get("article_url") or "")
            cfg["article_hint"] = payload.get("article_hint")
            tasks.append(self._enqueue_single_video(cfg))
        else:
            # Auto-pick Top N unique viral single stories from live Radar
            candidates = scan_trending_articles(limit=max(12, count * 2))
            picked = [a for a in candidates if a.image_url][:count] or candidates[:count]
            if not picked:
                return {"ok": False, "error": "Không quét được bài báo nào từ Radar."}
            for art in picked:
                cfg = dict(common)
                cfg["article_url"] = art.url
                cfg["article_hint"] = art.to_dict()
                tasks.append(self._enqueue_single_video(cfg))

        self.log(f"Đã thêm {len(tasks)} video vào hàng đợi render song song.")
        return {"ok": True, "queued": len(tasks), "tasks": tasks}

    def clear_render_queue(self) -> dict[str, Any]:
        with self.queue_lock:
            before = len(self.render_queue)
            self.render_queue = [
                t for t in self.render_queue if t.get("status") in {"queued", "rendering", "publishing"}
            ]
            removed = before - len(self.render_queue)
        return {"ok": True, "removed": removed}

    def stop_all_jobs(self) -> dict[str, Any]:
        try:
            cancelled = int(self._get_pipeline().cancel_all_active_jobs() or 0)
            self.log(f"Đã dừng {cancelled} job pipeline đang chạy.")
            return {"ok": True, "cancelled": cancelled}
        except Exception as exc:
            self.log(f"Lỗi khi dừng pipeline: {exc}")
            return {"ok": False, "error": str(exc), "cancelled": 0}

    def clear_finished_jobs(self) -> dict[str, Any]:
        terminal = {"posted", "failed", "skipped", "cancelled"}
        deleted = 0
        try:
            store = self._get_pipeline().store
            for job in store.get_all(limit=200):
                st = str(getattr(getattr(job, "status", ""), "value", getattr(job, "status", ""))).lower()
                if st in terminal:
                    store.delete(job.id)
                    deleted += 1
            self.activity_log.clear()
            self.log(f"Đã dọn {deleted} job kết thúc và làm sạch nhật ký.")
            return {"ok": True, "deleted": deleted}
        except Exception as exc:
            return {"ok": False, "error": str(exc), "deleted": deleted}

    def trigger_batch(self, reason: str = "schedule") -> dict[str, Any]:
        with self.lock:
            self.last_run_at = datetime.now(timezone.utc).isoformat()
            try:
                pipeline = self._get_pipeline()
                active = self._active_jobs_count()
                if active > 0:
                    msg = f"Bỏ qua ({reason}): đang có {active} job chạy."
                    self.log(msg)
                    return {"status": "skipped", "message": msg, "active_jobs": active}

                settings_obj = pipeline._load_settings()
                settings = (
                    settings_obj.to_dict()
                    if hasattr(settings_obj, "to_dict")
                    else (settings_obj if isinstance(settings_obj, dict) else {})
                )
                schedule = settings.get("schedule") if isinstance(settings.get("schedule"), dict) else {}
                script = settings.get("script") if isinstance(settings.get("script"), dict) else {}

                accounts = _build_account_targets(schedule)
                if not accounts:
                    msg = "Chưa bật tài khoản đăng bài nào (vào mục Kết nối MXH để bật YouTube/Facebook/TikTok)."
                    self.last_error = msg
                    self.log(msg)
                    return {"status": "error", "message": msg}

                base_config: dict[str, Any] = {
                    "auto_publish": True,
                    "publish_mode": str(schedule.get("publish_mode") or "auto"),
                    "dry_run": os.getenv("CLOUD_DRY_RUN", "").lower() in {"1", "true", "yes"}
                    or bool(schedule.get("dry_run", False)),
                }
                if script.get("target_seconds"):
                    try:
                        base_config["duration"] = int(script["target_seconds"])
                    except (TypeError, ValueError):
                        pass

                cloud_voice = os.getenv("CLOUD_TTS_VOICE", "").strip()
                if cloud_voice:
                    base_config["voice"] = cloud_voice

                try:
                    videos_per_account = max(1, int(os.getenv("CLOUD_VIDEOS_PER_RUN", "1")))
                except ValueError:
                    videos_per_account = 1

                max_jobs = len(accounts) * videos_per_account
                batch_id = uuid.uuid4().hex[:8]
                entry_offset_seed = max(0, int(pipeline.next_entry_offset_seed() or 0))
                created_ids: list[str] = []

                for idx, account in enumerate(accounts):
                    job_config = dict(base_config)
                    job_config["entry_offset"] = entry_offset_seed + idx
                    job_config["lazy_schedule_index"] = idx
                    job_config["account_video_index"] = 0
                    job_config["lazy_batch_id"] = batch_id
                    job_config["lazy_videos_per_account"] = videos_per_account
                    job_config["lazy_max_jobs"] = max_jobs
                    job_config["lazy_slot_order"] = list(range(max_jobs))
                    job_config["lazy_schedule_total"] = max_jobs
                    job_config["target_account"] = dict(account)
                    job_config["accounts"] = [dict(account)]

                    profile_dict: dict[str, Any] = {}
                    account_profiles = schedule.get("account_profiles")
                    if isinstance(account_profiles, dict):
                        found = account_profiles.get(
                            profile_key(
                                account.get("platform"),
                                account.get("account_id") or account.get("public_id"),
                            )
                        )
                        if isinstance(found, dict):
                            profile_dict = dict(found)
                    display_name = str(account.get("display_name") or "").strip()
                    if display_name and not profile_dict.get("channel_name"):
                        profile_dict["channel_name"] = display_name
                        profile_dict.setdefault("enabled", True)
                    if profile_dict:
                        job_config["account_video_profile"] = profile_dict

                    job = pipeline.create_job(config=job_config, platforms=[account["platform"]])
                    pipeline.start_job(job.id, background=True)
                    created_ids.append(job.id)

                self.last_created_jobs = created_ids
                self.last_error = None
                self.log(f"Batch {batch_id} ({reason}): đã khởi động {len(created_ids)} job.")
                return {"status": "started", "batch_id": batch_id, "job_ids": created_ids}
            except Exception as exc:
                self.last_error = str(exc)
                logger.exception("Batch trigger failed (%s)", reason)
                self.log(f"Lỗi khởi động batch ({reason}): {exc}")
                return {"status": "error", "message": str(exc)}

    def status_payload(self) -> dict[str, Any]:
        jobs = self._all_jobs(limit=50)
        recent_jobs: list[dict[str, Any]] = []
        crawled = scripted = rendered = published = active = 0
        active_states = {"pending", "scraping", "analyzing", "writing_script", "rendering", "posting"}
        past_crawl = {"analyzing", "writing_script", "rendering", "ready", "scheduled", "posting", "posted"}
        past_script = {"rendering", "ready", "scheduled", "posting", "posted"}
        past_render = {"ready", "scheduled", "posting", "posted"}

        for job in jobs:
            st = str(getattr(getattr(job, "status", ""), "value", getattr(job, "status", ""))).lower()
            cfg = job.config if isinstance(getattr(job, "config", None), dict) else {}
            target_acc = cfg.get("target_account") if isinstance(cfg.get("target_account"), dict) else {}
            platforms = [getattr(p, "value", str(p)) for p in (getattr(job, "platforms", None) or [])]
            title = (
                str(cfg.get("title") or "")
                or str((cfg.get("article") or {}).get("title") if isinstance(cfg.get("article"), dict) else "")
                or job.id
            )
            if st in active_states:
                active += 1
            if st in past_crawl or cfg.get("article"):
                crawled += 1
            if st in past_script or cfg.get("script"):
                scripted += 1
            if st in past_render or getattr(job, "output_path", None):
                rendered += 1
            if st == "posted":
                published += 1

            recent_jobs.append(
                {
                    "id": job.id,
                    "title": title,
                    "platform": ", ".join(platforms) or target_acc.get("platform") or "",
                    "account": target_acc.get("display_name") or target_acc.get("account_id") or "",
                    "progress": int(getattr(job, "progress", 0) or 0),
                    "status": st,
                    "error": getattr(job, "error_log", "") or "",
                    "updated_at": job.updated_at.isoformat() if getattr(job, "updated_at", None) else "",
                }
            )

        videos_count = len(list_rendered_videos(limit=60))
        rendered = max(rendered, videos_count)

        with self.queue_lock:
            queue_snapshot = [dict(t) for t in self.render_queue]
        active_renders = sum(1 for t in queue_snapshot if t.get("status") in {"queued", "rendering", "publishing"})
        latest_done = next((t for t in queue_snapshot if t.get("status") == "done" and t.get("result")), None)
        latest_err = next((t for t in queue_snapshot if t.get("status") == "failed"), None)

        social = list_all_social_accounts()
        social_summary = {
            plat: {
                "total": len(items),
                "ready": sum(1 for a in items if a.get("has_credentials")),
                "enabled": sum(1 for a in items if a.get("enabled")),
            }
            for plat, items in social.items()
        }

        next_run = None
        sched_job = self.scheduler.get_job("cloud_auto_publish")
        if sched_job and sched_job.next_run_time:
            next_run = sched_job.next_run_time.isoformat()

        return {
            "service": "NewsFlow Studio Cloud",
            "ok": True,
            "uptime_seconds": int((datetime.now(timezone.utc) - self.started_at).total_seconds()),
            "interval_minutes": self.interval_minutes,
            "render_concurrency": self.render_concurrency,
            "videos_count": videos_count,
            "last_run_at": self.last_run_at,
            "next_run_at": next_run,
            "last_error": self.last_error,
            "stats": {
                "crawled": crawled,
                "scripted": scripted,
                "rendered": rendered,
                "published": published,
                "active": active,
            },
            "social_summary": social_summary,
            "render_queue": queue_snapshot,
            "render_task": {
                "running": active_renders > 0,
                "active_count": active_renders,
                "title": queue_snapshot[0]["title"] if queue_snapshot else "",
                "last_result": latest_done["result"] if latest_done else None,
                "last_error": latest_err["error"] if latest_err else None,
            },
            "activity_log": list(self.activity_log),
            "recent_jobs": recent_jobs[:25],
        }


runner = CloudRunner()


class NewsroomHandler(BaseHTTPRequestHandler):
    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _send_html(self, html: str) -> None:
        body = html.encode("utf-8")
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0 or length > 4_000_000:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _check_admin_token(self) -> bool:
        token = os.getenv("CLOUD_ADMIN_TOKEN", "").strip()
        if not token:
            return True
        return self.headers.get("X-Admin-Token", "").strip() == token

    def _stream_video(self, filename: str) -> None:
        safe_name = Path(unquote(filename)).name
        out_dir = get_video_studio_output_dir().resolve()
        target = (out_dir / safe_name).resolve()
        if out_dir not in target.parents or not target.is_file() or target.suffix.lower() != ".mp4":
            self._send_json(404, {"error": "video_not_found"})
            return

        file_size = target.stat().st_size
        range_header = self.headers.get("Range")
        start, end = 0, file_size - 1
        status = 200
        if range_header and range_header.startswith("bytes="):
            parts = range_header.replace("bytes=", "").split("-", 1)
            try:
                if parts[0]:
                    start = int(parts[0])
                if len(parts) > 1 and parts[1]:
                    end = min(file_size - 1, int(parts[1]))
                if start <= end < file_size:
                    status = 206
            except ValueError:
                start, end = 0, file_size - 1

        chunk_len = end - start + 1
        try:
            self.send_response(status)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "public, max-age=3600")
            self.send_header("Content-Length", str(chunk_len))
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
            self.end_headers()

            with target.open("rb") as fh:
                fh.seek(start)
                remaining = chunk_len
                while remaining > 0:
                    buf = fh.read(min(262144, remaining))
                    if not buf:
                        break
                    self.wfile.write(buf)
                    remaining -= len(buf)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/":
            self._send_html(DASHBOARD_HTML)
            return
        if path in {"/health", "/status", "/api/status"}:
            self._send_json(200, runner.status_payload())
            return
        if path == "/api/settings":
            try:
                settings = AutoPublishSettingsStore().load().to_dict()
                self._send_json(200, {"ok": True, "settings": settings})
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})
            return
        if path == "/api/radar":
            articles = [a.to_dict() for a in scan_trending_articles(limit=18)]
            self._send_json(200, {"ok": True, "count": len(articles), "articles": articles})
            return
        if path == "/api/videos":
            self._send_json(200, {"ok": True, "videos": list_rendered_videos(limit=40)})
            return
        if path == "/api/social/accounts":
            self._send_json(200, {"ok": True, "accounts": list_all_social_accounts()})
            return
        if path.startswith("/videos/"):
            self._stream_video(path[len("/videos/") :])
            return
        self._send_json(404, {"error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if not self._check_admin_token():
            self._send_json(403, {"error": "forbidden"})
            return

        if path == "/trigger":
            self._send_json(200, runner.trigger_batch(reason="http_trigger"))
            return
        if path == "/api/stop":
            self._send_json(200, runner.stop_all_jobs())
            return
        if path == "/api/clear-jobs":
            self._send_json(200, runner.clear_finished_jobs())
            return
        if path == "/api/render-queue/clear":
            self._send_json(200, runner.clear_render_queue())
            return
        if path in {"/api/render-sample", "/api/render-batch"}:
            payload = self._read_json_body()
            res = runner.enqueue_batch(payload)
            self._send_json(200 if res.get("ok") else 400, res)
            return
        if path == "/api/settings":
            payload = self._read_json_body()
            try:
                store = AutoPublishSettingsStore()
                current = store.load().to_dict()
                for section in ("news_sources", "crawl", "script", "video", "schedule", "proxy", "affiliate", "donate"):
                    if isinstance(payload.get(section), dict):
                        merged = dict(current.get(section) or {})
                        merged.update(payload[section])
                        current[section] = merged
                store.save(AutoPublishSettings.from_dict(current))
                runner.log("Đã lưu cài đặt Auto Publish từ giao diện Web.")
                self._send_json(200, {"ok": True, "settings": current})
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return
        if path == "/api/social/verify":
            payload = self._read_json_body()
            res = verify_account_live(str(payload.get("platform") or ""), str(payload.get("account_id") or ""))
            self._send_json(200, res)
            return
        if path == "/api/social/verify-all":
            self._send_json(200, {"ok": True, "results": verify_all_accounts()})
            return
        if path == "/api/social/oauth/login":
            payload = self._read_json_body()
            try:
                res = start_oauth_browser_login(
                    platform=str(payload.get("platform") or ""),
                    app_id=str(payload.get("app_id") or ""),
                    app_secret=str(payload.get("app_secret") or ""),
                    auto_enable=True,
                )
                runner.log(f"Đăng nhập OAuth {res['platform']} thành công ({res['count']} kênh).")
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return
        if path == "/api/videos/delete":
            payload = self._read_json_body()
            safe_name = Path(str(payload.get("filename") or "")).name
            out_dir = get_video_studio_output_dir().resolve()
            target = (out_dir / safe_name).resolve()
            if out_dir not in target.parents or not target.is_file() or target.suffix.lower() != ".mp4":
                self._send_json(404, {"ok": False, "error": "Không tìm thấy video để xóa."})
                return
            try:
                target.unlink(missing_ok=True)
                target.with_suffix(".meta.json").unlink(missing_ok=True)
                runner.log(f"Đã xóa video: {safe_name}")
                self._send_json(200, {"ok": True, "deleted": safe_name})
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return
        if path == "/api/social/toggle":
            payload = self._read_json_body()
            try:
                res = toggle_account_autopublish(
                    str(payload.get("platform") or ""),
                    str(payload.get("account_id") or ""),
                    str(payload.get("display_name") or ""),
                    bool(payload.get("enabled", True)),
                )
                runner.log(f"Cập nhật trạng thái đăng {res['platform']}:{res['account_id']} -> {res['enabled']}")
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return
        if path == "/api/social/connect/facebook":
            payload = self._read_json_body()
            try:
                res = connect_facebook_pages(
                    access_token=str(payload.get("access_token") or ""),
                    page_id=str(payload.get("page_id") or ""),
                    display_name=str(payload.get("display_name") or ""),
                    auto_enable=bool(payload.get("auto_enable", True)),
                )
                runner.log(f"Đã kết nối {res['count']} Facebook Page thành công.")
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return
        if path == "/api/social/connect/youtube":
            payload = self._read_json_body()
            try:
                res = connect_youtube_token(
                    token_json=str(payload.get("token_json") or ""),
                    channel_id=str(payload.get("channel_id") or ""),
                    display_name=str(payload.get("display_name") or ""),
                    auto_enable=bool(payload.get("auto_enable", True)),
                )
                runner.log(f"Đã kết nối kênh YouTube: {res['display_name']} ({res['channel_id']})")
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return
        if path == "/api/social/connect/tiktok":
            payload = self._read_json_body()
            try:
                res = connect_tiktok_account(
                    username=str(payload.get("username") or ""),
                    mode=str(payload.get("mode") or "cookie"),
                    access_token=str(payload.get("access_token") or ""),
                    session_json=str(payload.get("session_json") or ""),
                    proxy=str(payload.get("proxy") or ""),
                    auto_enable=bool(payload.get("auto_enable", True)),
                )
                runner.log(f"Đã kết nối tài khoản TikTok @{res['username']} ({res['mode']})")
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return
        if path == "/api/social/publish-video":
            payload = self._read_json_body()
            try:
                filename = Path(str(payload.get("filename") or "")).name
                out_dir = get_video_studio_output_dir().resolve()
                video_path = (out_dir / filename).resolve()
                if out_dir not in video_path.parents or not video_path.is_file():
                    self._send_json(404, {"ok": False, "error": "Không tìm thấy file video."})
                    return
                tags = payload.get("hashtags") or []
                if isinstance(tags, str):
                    tags = [t.strip().lstrip("#") for t in tags.replace(",", " ").split() if t.strip()]
                results = publish_video_to_accounts(
                    video_path=video_path,
                    title=str(payload.get("title") or video_path.stem),
                    caption=str(payload.get("caption") or payload.get("title") or video_path.stem),
                    hashtags=tags,
                    targets=payload.get("targets") or [],
                    dry_run=bool(payload.get("dry_run", False)),
                )
                ok_cnt = sum(1 for r in results if r.get("success"))
                if ok_cnt > 0 and not payload.get("dry_run"):
                    try:
                        sch = AutoPublishSettingsStore().load().to_dict().get("schedule") or {}
                        if sch.get("delete_after_publish"):
                            video_path.unlink(missing_ok=True)
                            video_path.with_suffix(".meta.json").unlink(missing_ok=True)
                            runner.log(f"Đã tự xóa {filename} sau khi đăng thành công.")
                    except Exception:
                        pass
                runner.log(f"Đăng {filename}: thành công {ok_cnt}/{len(results)} kênh.")
                self._send_json(200, {"ok": ok_cnt > 0, "results": results})
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return
        if path == "/api/deploy-hf":
            payload = self._read_json_body()
            try:
                from app.core.config import AppConfig
                from deploy_hf import deploy_to_huggingface_space

                gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
                if not gemini_key:
                    gemini_key = (AppConfig.load().secrets.gemini_api_key or "").strip()
                res = deploy_to_huggingface_space(
                    token=str(payload.get("token") or ""),
                    space_name=str(payload.get("space_name") or "news-autopublish-cloud"),
                    private=True,
                    gemini_api_key=gemini_key,
                    cloud_tts_voice=str(payload.get("cloud_tts_voice") or "nghitts:banmai"),
                    interval_minutes=int(payload.get("interval_minutes") or 120),
                    admin_token=str(payload.get("admin_token") or ""),
                    sync_state=bool(payload.get("sync_state", True)),
                )
                runner.log(f"Deploy Hugging Face Space thành công: {res.get('live_url')}")
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return
        self._send_json(404, {"error": "not_found"})

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        logger.debug("HTTP: " + format, *args)


def main() -> None:
    port = int(os.getenv("PORT", "7860"))
    auto_start = os.getenv("AUTO_START_ON_BOOT", "0").strip().lower() in {"1", "true", "yes"}

    runner.scheduler.add_job(
        runner.trigger_batch,
        trigger=IntervalTrigger(minutes=runner.interval_minutes),
        id="cloud_auto_publish",
        kwargs={"reason": "interval"},
        replace_existing=True,
    )
    runner.scheduler.start()
    logger.info("Cloud Newsroom scheduler started (interval=%d min)", runner.interval_minutes)

    if auto_start:
        threading.Thread(
            target=lambda: (time.sleep(5), runner.trigger_batch(reason="boot")),
            daemon=True,
        ).start()

    server = ThreadingHTTPServer(("0.0.0.0", port), NewsroomHandler)
    logger.info("NewsFlow Studio iOS Web UI listening on http://localhost:%d", port)

    def _shutdown(signum: int, _frame: Any) -> None:
        logger.info("Signal %s received, shutting down...", signum)
        runner.scheduler.shutdown(wait=False)
        runner.render_pool.shutdown(wait=False)
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    server.serve_forever()


if __name__ == "__main__":
    main()
