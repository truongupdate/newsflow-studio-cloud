from __future__ import annotations

import json
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from typing import Any

from app.core.accounts.account_manager import AccountManager
from app.core.database import AppDatabase
from app.core.reup.campaigns import ReupCampaignTarget, video_content_hash, video_identity_hash
from app.core.reup.file_post_action import FilePostActionService
from app.core.reup.models import RUNNABLE_REUP_STATUSES, ReupJob, ReupStatus, parse_schedule_time
from app.core.reup.preprocess import needs_preprocess, prepare_video_for_reup
from app.core.reup.token_store import TokenVault
from app.core.reup.uploaders import ReupAuthError, is_permanent_upload_error, uploader_for_platform

QueueEvent = dict[str, Any]
QueueCallback = Callable[[QueueEvent], None]


class ReupQueue:
    def __init__(
        self,
        database: AppDatabase | None = None,
        *,
        vault: TokenVault | None = None,
        delay_seconds: int = 5,
        ffmpeg_path: str = "ffmpeg",
        ffprobe_path: str = "ffprobe",
        output_dir: str = "",
        account_manager: AccountManager | None = None,
    ):
        self.database = database or AppDatabase()
        self.vault = vault or TokenVault()
        self.delay_seconds = max(0, int(delay_seconds))
        self.ffmpeg_path = ffmpeg_path or "ffmpeg"
        self.ffprobe_path = ffprobe_path or "ffprobe"
        self.output_dir = output_dir or str(Path.home() / ".ai_video_factory_pro" / "outputs")
        self.account_manager = account_manager or AccountManager(self.database, legacy_vault=self.vault)
        self.file_post_action = FilePostActionService(self.database)
        self.cancel_event = Event()
        self.pause_event = Event()
        self.running = False

    def add_job(self, job: ReupJob, *, draft: bool = False) -> str:
        job.normalized()
        if draft:
            job.status = ReupStatus.DRAFT.value
            job.progress = 0
        else:
            self.validate_job(job)
            if job.status == ReupStatus.WAITING_SCHEDULE.value:
                job.status = ReupStatus.WAITING_SCHEDULE.value
            else:
                job.status = ReupStatus.PENDING.value
            job.progress = 0
        job.options = self._options_with_checkpoint(job, "created")
        self.database.upsert_reup_job(job)
        self.database.append_reup_log(job.id, "Đã tạo job Reup.")
        return job.id

    def validate_job(self, job: ReupJob) -> None:
        job.normalized()
        if not job.consent_confirmed:
            raise ValueError("Cần xác nhận quyền sở hữu/quyền đăng lại video trước khi upload.")
        if not job.platform:
            raise ValueError("Chưa chọn nền tảng.")
        if not job.account_id:
            raise ValueError("Chưa chọn tài khoản đăng.")
        if not job.video_path:
            raise ValueError("Chưa chọn video đầu vào.")
        path = Path(job.video_path)
        if not path.exists() or not path.is_file():
            raise FileNotFoundError(f"Video không tồn tại: {job.video_path}")
        max_file_size_mb = float((job.options or {}).get("max_file_size_mb") or 0)
        if max_file_size_mb > 0 and path.stat().st_size > max_file_size_mb * 1024 * 1024:
            raise ValueError(f"File quá lớn cho cấu hình hiện tại: giới hạn {max_file_size_mb:g} MB.")
        if not job.title:
            raise ValueError("Tiêu đề không được để trống.")
        if job.thumbnail_path and not Path(job.thumbnail_path).is_file():
            raise FileNotFoundError(f"Thumbnail không tồn tại: {job.thumbnail_path}")

    def run(
        self,
        job_ids: list[str] | None = None,
        *,
        on_event: QueueCallback | None = None,
        max_concurrent: int = 1,
    ) -> None:
        """Run queued jobs.

        ``max_concurrent`` caps how many jobs upload in parallel. With 1 (default)
        the loop is sequential and behaves exactly as before. Above 1, jobs run
        through a ThreadPoolExecutor so a finished slot pulls the next job in
        immediately, instead of fanning out N parallel uploads of an N-sized
        selection.
        """
        self.running = True
        self.cancel_event.clear()
        try:
            jobs = self._load_jobs(job_ids)
            slots = max(1, int(max_concurrent or 1))
            if slots <= 1:
                for index, job in enumerate(jobs):
                    if self.cancel_event.is_set():
                        self._cancel_job(job, on_event)
                        continue
                    self._wait_if_paused()
                    if index > 0:
                        self._sleep_with_cancel(max(job.delay_seconds, self.delay_seconds))
                    self._run_one(job, on_event=on_event)
            else:
                self._run_pool(jobs, on_event=on_event, slots=slots)
        finally:
            self.running = False
            self._emit(on_event, {"type": "queue_finished"})

    def _run_pool(
        self,
        jobs: list[ReupJob],
        *,
        on_event: QueueCallback | None,
        slots: int,
    ) -> None:
        """Bounded-pool driver: keeps at most ``slots`` jobs in flight."""
        if not jobs:
            return
        pending = list(jobs)
        with ThreadPoolExecutor(max_workers=slots) as pool:
            in_flight: dict[Any, ReupJob] = {}
            while pending or in_flight:
                while pending and len(in_flight) < slots and not self.cancel_event.is_set():
                    self._wait_if_paused()
                    job = pending.pop(0)
                    future = pool.submit(self._run_one, job, on_event=on_event)
                    in_flight[future] = job
                if self.cancel_event.is_set():
                    for job in pending:
                        self._cancel_job(job, on_event)
                    pending.clear()
                    if not in_flight:
                        break
                if not in_flight:
                    break
                done, _ = wait(list(in_flight.keys()), return_when=FIRST_COMPLETED)
                for future in done:
                    in_flight.pop(future, None)
                    exc = future.exception()
                    if exc is not None:
                        self._emit(
                            on_event,
                            {"type": "job_error", "message": f"Worker crashed: {exc}"},
                        )

    def cancel(self, job_id: str | None = None) -> None:
        if job_id:
            self.database.update_reup_job(
                job_id, status=ReupStatus.CANCELLED.value, error_message="Người dùng đã hủy job."
            )
            self.database.append_reup_log(job_id, "Người dùng đã hủy job.")
            return
        self.cancel_event.set()
        for row in self.database.list_reup_jobs(limit=5000):
            if row.get("status") in {
                ReupStatus.PENDING.value,
                ReupStatus.PROCESSING.value,
                ReupStatus.UPLOADING.value,
                ReupStatus.RETRYING.value,
            }:
                self.database.update_reup_job(
                    row["id"], status=ReupStatus.CANCELLED.value, error_message="Người dùng đã hủy queue."
                )
                self.database.append_reup_log(row["id"], "Người dùng đã hủy queue.")

    def pause(self) -> None:
        self.pause_event.set()
        for row in self.database.list_reup_jobs(limit=5000):
            if row.get("status") in {ReupStatus.PENDING.value, ReupStatus.READY.value, ReupStatus.RETRYING.value}:
                self.database.append_reup_log(row["id"], "Queue đã tạm dừng trước khi chạy job này.")

    def resume(self) -> None:
        self.pause_event.clear()
        for row in self.database.list_reup_jobs(limit=5000):
            if row.get("status") in {ReupStatus.PENDING.value, ReupStatus.READY.value, ReupStatus.RETRYING.value}:
                self.database.append_reup_log(row["id"], "Queue đã tiếp tục.")

    def retry_job(self, job_id: str) -> None:
        row = self.database.get_reup_job(job_id)
        options = {}
        if row:
            options = self._options_with_checkpoint(ReupJob.from_row(row), "retry_requested")
        self.database.update_reup_job(
            job_id,
            status=ReupStatus.PENDING.value,
            progress=0,
            error_message="",
            attempts=0,
            options_json=json.dumps(options, ensure_ascii=False) if options else "{}",
        )
        self.database.append_reup_log(job_id, "Đã đưa job về pending để retry.")

    def mark_interrupted_running_jobs(self) -> int:
        count = 0
        for row in self.database.list_reup_jobs(limit=5000):
            if row.get("status") in {
                ReupStatus.PROCESSING.value,
                ReupStatus.UPLOADING.value,
                ReupStatus.RETRYING.value,
            }:
                job = ReupJob.from_row(row)
                options = self._options_with_checkpoint(
                    job,
                    "interrupted",
                    f"status={row.get('status')} progress={int(row.get('progress') or 0)}",
                )
                message = "Ứng dụng đã đóng khi job đang chạy. Job đã được đưa về trạng thái retryable."
                self.database.update_reup_job(
                    row["id"],
                    status=ReupStatus.RETRYING.value,
                    progress=max(1, int(row.get("progress") or 0)),
                    error_message=message,
                    options_json=json.dumps(options, ensure_ascii=False),
                )
                self.database.append_reup_log(row["id"], message)
                count += 1
        return count

    def _load_jobs(self, job_ids: list[str] | None) -> list[ReupJob]:
        selected = set(job_ids or [])
        selected_order = {job_id: index for index, job_id in enumerate(job_ids or [])}
        rows = self.database.list_reup_jobs(limit=5000)
        jobs: list[ReupJob] = []
        for row in rows:
            if selected and row["id"] not in selected:
                continue
            if row.get("status") not in RUNNABLE_REUP_STATUSES:
                continue
            if row.get("status") == ReupStatus.WAITING_SCHEDULE.value:
                scheduled = parse_schedule_time(str(row.get("schedule_time") or ""))
                if not scheduled or scheduled > datetime.now(UTC):
                    continue
            jobs.append(ReupJob.from_row(row))
        if selected_order:
            jobs.sort(key=lambda item: selected_order.get(item.id, len(selected_order)))
        else:
            jobs.sort(key=lambda item: (item.created_at, item.id))
        return jobs

    def _run_one(self, job: ReupJob, *, on_event: QueueCallback | None) -> None:
        max_retries = max(0, int(job.max_retries))
        attempt = int(job.attempts or 0)
        while attempt <= max_retries and not self.cancel_event.is_set():
            self._wait_if_paused()
            attempt += 1
            try:
                self.validate_job(job)
                status = ReupStatus.PROCESSING.value if attempt == 1 else ReupStatus.RETRYING.value
                claimed = self.database.try_update_reup_status(
                    job.id,
                    RUNNABLE_REUP_STATUSES,
                    status=status,
                    attempts=attempt,
                    retry_count=max(0, attempt - 1),
                    started_at=time.time(),
                    progress=1,
                    error_message="",
                    options_json=json.dumps(
                        self._options_with_checkpoint(job, "start_upload", f"attempt={attempt}"), ensure_ascii=False
                    ),
                )
                if not claimed:
                    self._log(job.id, "Bỏ qua job vì trạng thái đã thay đổi hoặc đang được queue khác xử lý.")
                    self._emit(on_event, {"type": "job_skipped", "job_id": job.id, "status": "skipped"})
                    return
                self._log(job.id, f"Bắt đầu upload attempt {attempt}/{max_retries + 1}.")
                self._emit(on_event, {"type": "job_started", "job_id": job.id, "attempt": attempt})
                account_info = self._validate_account_ready(job)
                account_message = str(account_info.get("message") or "")
                if account_message:
                    self._log(job.id, account_message)
                uploader = uploader_for_platform(job.platform, self.vault, account_id=job.account_id)
                uploader.checkAuth()
                if needs_preprocess(job):
                    self.database.update_reup_job(
                        job.id,
                        status=ReupStatus.PROCESSING.value,
                        progress=2,
                        options_json=json.dumps(self._options_with_checkpoint(job, "preprocess"), ensure_ascii=False),
                    )
                    prepared = prepare_video_for_reup(
                        job,
                        ffmpeg_path=self.ffmpeg_path,
                        ffprobe_path=self.ffprobe_path,
                        output_dir=self.output_dir,
                        cancel_event=self.cancel_event,
                        on_progress=lambda percent, step: self._handle_progress(job, percent, step, on_event),
                        on_log=lambda message: self._log(job.id, message),
                    )
                    job.video_path = prepared
                    self.database.update_reup_job(
                        job.id,
                        video_path=prepared,
                        progress=35,
                        options_json=json.dumps(
                            self._options_with_checkpoint(job, "preprocess_done", prepared), ensure_ascii=False
                        ),
                    )
                    self._log(job.id, f"Đã render lại video trước khi upload: {prepared}")
                self.database.update_reup_job(
                    job.id,
                    status=ReupStatus.UPLOADING.value,
                    progress=max(job.progress, 36 if needs_preprocess(job) else 2),
                    options_json=json.dumps(self._options_with_checkpoint(job, "uploading"), ensure_ascii=False),
                )

                def progress(percent: int, step: str) -> None:
                    if needs_preprocess(job):
                        value = 35 + int(max(0, min(100, int(percent))) * 0.65)
                    else:
                        value = max(0, min(100, int(percent)))
                    self._handle_progress(job, value, step, on_event, status=ReupStatus.UPLOADING.value)

                result = uploader.uploadVideo(
                    job, on_progress=progress, on_log=lambda message: self._log(job.id, message)
                )
                remote_id = str(result.get("remote_id") or "")
                publish_url = str(result.get("publish_url") or "")
                self.database.update_reup_job(
                    job.id,
                    status=ReupStatus.PUBLISHED.value,
                    progress=100,
                    error_message="",
                    remote_id=remote_id,
                    remote_url=publish_url,
                    publish_url=publish_url,
                    finished_at=time.time(),
                    options_json=json.dumps(
                        self._options_with_checkpoint(job, "published", publish_url or remote_id), ensure_ascii=False
                    ),
                )
                self._log(job.id, f"Upload hoàn tất. remote_id={remote_id} url={publish_url}")
                self._record_uploaded_history(job, remote_id=remote_id, publish_url=publish_url)
                file_action_result = self.file_post_action.handle_after_publish(job)
                self._log(job.id, f"File action: {file_action_result.status} | {file_action_result.message}")
                self._emit(on_event, {"type": "job_finished", "job_id": job.id, "status": ReupStatus.PUBLISHED.value})
                return
            except Exception as exc:
                message = str(exc)
                self._log(job.id, f"Lỗi attempt {attempt}: {message}")
                if self.cancel_event.is_set():
                    self._cancel_job(job, on_event)
                    return
                if is_permanent_upload_error(exc) or attempt > max_retries:
                    self.database.update_reup_job(
                        job.id,
                        status=ReupStatus.FAILED.value,
                        error_message=message,
                        attempts=attempt,
                        retry_count=max(0, attempt - 1),
                        finished_at=time.time(),
                        options_json=json.dumps(
                            self._options_with_checkpoint(job, "failed", message), ensure_ascii=False
                        ),
                    )
                    self._emit(
                        on_event,
                        {"type": "job_finished", "job_id": job.id, "status": ReupStatus.FAILED.value, "error": message},
                    )
                    return
                self.database.update_reup_job(
                    job.id,
                    status=ReupStatus.RETRYING.value,
                    error_message=message,
                    attempts=attempt,
                    options_json=json.dumps(
                        self._options_with_checkpoint(job, "retry_wait", message), ensure_ascii=False
                    ),
                )
                self._emit(on_event, {"type": "job_retry", "job_id": job.id, "attempt": attempt, "error": message})
                self._sleep_with_cancel(max(job.delay_seconds, self.delay_seconds, attempt * 2))

    def _validate_account_ready(self, job: ReupJob) -> dict[str, Any]:
        try:
            result = self.account_manager.ensure_ready_for_upload(job.platform, job.account_id)
        except (PermissionError, ValueError, RuntimeError) as exc:
            raise ReupAuthError(str(exc)) from exc
        if result.get("status") == "legacy_unchecked":
            return result
        if not result.get("ok"):
            raise ReupAuthError(str(result.get("message") or "Tài khoản chưa đủ điều kiện upload."))
        return result

    def _cancel_job(self, job: ReupJob, on_event: QueueCallback | None) -> None:
        self.database.update_reup_job(job.id, status=ReupStatus.CANCELLED.value, error_message="Người dùng đã hủy job.")
        self._log(job.id, "Job đã bị hủy.")
        self._emit(on_event, {"type": "job_finished", "job_id": job.id, "status": ReupStatus.CANCELLED.value})

    def _handle_progress(
        self,
        job: ReupJob,
        percent: int,
        step: str,
        on_event: QueueCallback | None,
        *,
        status: str | None = None,
    ) -> None:
        value = max(0, min(100, int(percent)))
        changes: dict[str, Any] = {"progress": value}
        if status:
            changes["status"] = status
        changes["options_json"] = json.dumps(
            self._options_with_checkpoint(job, step, f"progress={value}"), ensure_ascii=False
        )
        self.database.update_reup_job(job.id, **changes)
        self._log(job.id, step)
        self._emit(on_event, {"type": "job_progress", "job_id": job.id, "progress": value, "message": step})

    def _sleep_with_cancel(self, seconds: int) -> None:
        deadline = time.time() + max(0, seconds)
        while time.time() < deadline and not self.cancel_event.is_set():
            self._wait_if_paused()
            time.sleep(0.2)

    def _wait_if_paused(self) -> None:
        while self.pause_event.is_set() and not self.cancel_event.is_set():
            time.sleep(0.2)

    def _log(self, job_id: str, message: str) -> None:
        self.database.append_reup_log(job_id, message)

    def _options_with_checkpoint(self, job: ReupJob, step: str, detail: str = "") -> dict[str, Any]:
        options = dict(job.options or {})
        checkpoint = dict(options.get("resume_checkpoint") or {})
        checkpoint.update(
            {
                "step": step,
                "detail": detail,
                "video_path": job.video_path,
                "attempts": int(job.attempts or 0),
                "updated_at": time.time(),
            }
        )
        options["resume_checkpoint"] = checkpoint
        job.options = options
        return options

    def _record_uploaded_history(self, job: ReupJob, *, remote_id: str, publish_url: str) -> None:
        try:
            digest = video_content_hash(job.video_path)
            identity_hash = video_identity_hash(job.video_path)
        except OSError:
            return
        campaign_id = str((job.options or {}).get("campaign_id") or "")
        video_id = str((job.options or {}).get("video_id") or "")
        self.database.add_uploaded_video_history(
            video_hash=digest,
            identity_hash=identity_hash,
            video_path=job.video_path,
            platform=job.platform,
            account_id=job.account_id,
            remote_id=remote_id,
            remote_url=publish_url,
            publish_url=publish_url,
            campaign_id=campaign_id,
            job_id=job.id,
            title=job.title,
        )
        if not campaign_id or not video_id:
            return
        for target in self.database.list_reup_campaign_targets(campaign_id):
            if target.get("video_id") != video_id or target.get("job_id") != job.id:
                continue
            self.database.upsert_reup_campaign_target(
                ReupCampaignTarget(
                    id=str(target["id"]),
                    campaign_id=campaign_id,
                    video_id=video_id,
                    platform=job.platform,
                    account_id=job.account_id,
                    status=ReupStatus.PUBLISHED.value,
                    schedule_time=str(target.get("schedule_time") or ""),
                    job_id=job.id,
                    metadata=dict(target.get("metadata") or {}),
                    created_at=float(target.get("created_at") or 0),
                )
            )
            break

    def _emit(self, on_event: QueueCallback | None, event: QueueEvent) -> None:
        if on_event:
            on_event(event)
