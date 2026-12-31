from __future__ import annotations

import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from app.core.database import AppDatabase
from app.core.reup.models import ReupJob, ReupStatus

try:
    from send2trash import send2trash
except Exception:  # pragma: no cover - optional dependency
    send2trash = None


@dataclass(slots=True)
class FilePostActionResult:
    status: str
    action: str
    message: str
    video_path: str


class FilePostActionService:
    def __init__(self, database: AppDatabase | None = None):
        self.database = database or AppDatabase()

    def handle_after_publish(self, job: ReupJob) -> FilePostActionResult:
        action = str((job.options or {}).get("post_upload_file_action") or "none").strip().lower()
        if action in {"", "none"}:
            return self._record(job, action="none", status="skipped", message="Khong xu ly file local sau khi dang.")
        if "://" in str(job.video_path or ""):
            return self._record(job, action=action, status="skipped", message="Chi xu ly file video local tren may.")
        source = Path(job.video_path)
        if not source.exists():
            return self._record(job, action=action, status="skipped", message="File local khong con ton tai.")
        related_rows = [
            row
            for row in self.database.list_reup_jobs(limit=5000)
            if str(row.get("video_path") or "") == job.video_path
        ]
        related_job_ids = [str(row.get("id") or "") for row in related_rows if str(row.get("id") or "")]
        remote_urls = [
            str(row.get("publish_url") or row.get("remote_url") or "")
            for row in related_rows
            if str(row.get("publish_url") or row.get("remote_url") or "")
        ]
        related_channels = [
            str(row.get("account_id") or "") for row in related_rows if str(row.get("account_id") or "")
        ]
        if self._already_processed(job.video_path):
            return self._record(
                job,
                action=action,
                status="skipped",
                message="File da duoc xu ly truoc do.",
                related_job_ids=related_job_ids,
                remote_urls=remote_urls,
                related_channels=related_channels,
            )
        statuses = {str(row.get("status") or "") for row in related_rows}
        if ReupStatus.FAILED.value in statuses:
            return self._record(
                job,
                action=action,
                status="skipped",
                message="Co job failed, bo qua xu ly file.",
                related_job_ids=related_job_ids,
                remote_urls=remote_urls,
                related_channels=related_channels,
            )
        should_wait_all = bool((job.options or {}).get("post_upload_wait_all")) or len(related_rows) > 1
        if should_wait_all and statuses and statuses != {ReupStatus.PUBLISHED.value}:
            return self._record(
                job,
                action=action,
                status="pending",
                message="Dang cho tat ca kenh/job cua video published.",
                related_job_ids=related_job_ids,
                remote_urls=remote_urls,
                related_channels=related_channels,
            )
        if bool((job.options or {}).get("post_upload_write_log")):
            self._write_log_file(
                job.video_path,
                remote_urls=remote_urls,
                related_job_ids=related_job_ids,
                related_channels=related_channels,
                action=action,
            )
        if action == "move_done":
            target_dir = source.parent / "Done"
            target_dir.mkdir(parents=True, exist_ok=True)
            target = self._unique_target(target_dir / source.name)
            shutil.move(str(source), str(target))
            return self._record(
                job,
                action=action,
                status="done",
                message=f"Da chuyen file local vao {target}.",
                related_job_ids=related_job_ids,
                remote_urls=remote_urls,
                related_channels=related_channels,
            )
        if action == "move_custom":
            target_dir = Path(str((job.options or {}).get("post_upload_custom_dir") or "")).expanduser()
            if not str(target_dir).strip():
                return self._record(
                    job,
                    action=action,
                    status="skipped",
                    message="Chua cau hinh thu muc dich.",
                    related_job_ids=related_job_ids,
                    remote_urls=remote_urls,
                    related_channels=related_channels,
                )
            target_dir.mkdir(parents=True, exist_ok=True)
            target = self._unique_target(target_dir / source.name)
            shutil.move(str(source), str(target))
            return self._record(
                job,
                action=action,
                status="done",
                message=f"Da chuyen file local sang thu muc tuy chon: {target}.",
                related_job_ids=related_job_ids,
                remote_urls=remote_urls,
                related_channels=related_channels,
            )
        if action == "trash":
            if send2trash is None:
                return self._record(
                    job,
                    action=action,
                    status="skipped",
                    message="Khong co send2trash de dua file vao thung rac.",
                    related_job_ids=related_job_ids,
                    remote_urls=remote_urls,
                    related_channels=related_channels,
                )
            send2trash(str(source))
            return self._record(
                job,
                action=action,
                status="done",
                message="Da chuyen file local vao thung rac he thong.",
                related_job_ids=related_job_ids,
                remote_urls=remote_urls,
                related_channels=related_channels,
            )
        if action == "delete":
            if bool((job.options or {}).get("post_upload_require_confirm")) and not bool(
                (job.options or {}).get("post_upload_delete_confirmed")
            ):
                return self._record(
                    job,
                    action=action,
                    status="skipped",
                    message="Chua xac nhan xoa vinh vien.",
                    related_job_ids=related_job_ids,
                    remote_urls=remote_urls,
                    related_channels=related_channels,
                )
            source.unlink(missing_ok=False)
            return self._record(
                job,
                action=action,
                status="done",
                message="Da xoa vinh vien file local.",
                related_job_ids=related_job_ids,
                remote_urls=remote_urls,
                related_channels=related_channels,
            )
        return self._record(
            job,
            action=action,
            status="skipped",
            message=f"Hanh dong khong ho tro: {action}",
            related_job_ids=related_job_ids,
            remote_urls=remote_urls,
            related_channels=related_channels,
        )

    def _already_processed(self, video_path: str) -> bool:
        rows = self.database.list_reup_file_actions(video_path, limit=20)
        return any(str(row.get("status") or "") == "done" for row in rows)

    def _unique_target(self, target: Path) -> Path:
        if not target.exists():
            return target
        stem = target.stem
        suffix = target.suffix
        parent = target.parent
        index = 1
        while True:
            candidate = parent / f"{stem}_{index}{suffix}"
            if not candidate.exists():
                return candidate
            index += 1

    def _write_log_file(
        self,
        video_path: str,
        *,
        remote_urls: list[str],
        related_job_ids: list[str],
        related_channels: list[str],
        action: str,
    ) -> None:
        source = Path(video_path)
        log_path = source.with_name(source.stem + ".upload.txt")
        lines = [
            f"file={source.name}",
            f"path={source}",
            f"time={time.strftime('%Y-%m-%d %H:%M:%S')}",
            f"action={action}",
            f"channels={', '.join(related_channels)}",
            f"remote_urls={', '.join(item for item in remote_urls if item)}",
            f"job_ids={', '.join(related_job_ids)}",
        ]
        log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        try:
            os.chmod(log_path, 0o600)
        except OSError:
            pass

    def _record(
        self,
        job: ReupJob,
        *,
        action: str,
        status: str,
        message: str,
        related_job_ids: list[str] | None = None,
        remote_urls: list[str] | None = None,
        related_channels: list[str] | None = None,
    ) -> FilePostActionResult:
        related_job_ids = related_job_ids or [job.id]
        remote_urls = remote_urls or [job.publish_url]
        related_channels = related_channels or [job.account_id]
        self.database.add_reup_file_action_history(
            video_path=job.video_path,
            action=action,
            status=status,
            message=f"{message} | channels={', '.join(related_channels)} | remote_urls={', '.join(item for item in remote_urls if item)}",
            related_job_ids=related_job_ids,
            remote_urls=remote_urls,
        )
        for job_id in related_job_ids:
            self.database.update_reup_job(job_id, file_action=f"{action}:{status}")
            self.database.append_reup_log(job_id, f"File action | {message}")
        return FilePostActionResult(status=status, action=action, message=message, video_path=job.video_path)
