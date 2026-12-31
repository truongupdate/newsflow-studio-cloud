from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from app.core.accounts.account_manager import AccountManager
from app.core.database import AppDatabase
from app.core.models.errors import AppError, ValidationError
from app.core.reup.campaigns import video_content_hash
from app.core.reup.models import ReupJob, normalize_platform, normalize_tags, parse_schedule_time
from app.core.services.ffmpeg_service import FfmpegService


@dataclass(slots=True)
class PreflightIssue:
    level: str
    message: str
    code: str = ""


@dataclass(slots=True)
class PreflightResult:
    ok: bool
    warnings: list[PreflightIssue] = field(default_factory=list)
    errors: list[PreflightIssue] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def status_label(self) -> str:
        if self.errors:
            return "Lỗi"
        if self.warnings:
            return "Cảnh báo"
        return "OK"

    @property
    def summary(self) -> str:
        items = [issue.message for issue in [*self.errors, *self.warnings]]
        return "; ".join(items) if items else "OK có thể tạo job"


class ReupPreflightService:
    def __init__(
        self,
        database: AppDatabase,
        *,
        ffmpeg: FfmpegService | None = None,
        account_manager: AccountManager | None = None,
    ):
        self.database = database
        self.ffmpeg = ffmpeg or FfmpegService()
        self.account_manager = account_manager or AccountManager(database)

    def check_job(self, job: ReupJob, *, check_account: bool = True, check_duplicate: bool = True) -> PreflightResult:
        job.normalized()
        warnings: list[PreflightIssue] = []
        errors: list[PreflightIssue] = []
        metadata: dict[str, Any] = {}
        platform = normalize_platform(job.platform)
        path = Path(job.video_path)

        if not job.consent_confirmed:
            errors.append(PreflightIssue("error", "Chưa xác nhận quyền sở hữu/quyền đăng lại video.", "rights"))
        if not platform:
            errors.append(PreflightIssue("error", "Chưa chọn nền tảng đăng.", "platform"))
        if not job.account_id:
            errors.append(PreflightIssue("error", "Chưa chọn tài khoản/kênh đăng.", "account"))
        if not job.title.strip():
            errors.append(PreflightIssue("error", "Title đang trống.", "title"))
        self._check_text_limits(job, platform, warnings, errors)
        self._check_schedule(job, warnings, errors)
        self._check_thumbnail(job, errors)

        if not path.exists() or not path.is_file():
            errors.append(PreflightIssue("error", f"Video không tồn tại: {job.video_path}", "missing_video"))
        else:
            metadata.update(self._probe_video(path, platform, warnings, errors))
            if check_duplicate:
                self._check_duplicate(path, job, warnings)

        if check_account and job.account_id:
            try:
                info = self.account_manager.ensure_ready_for_upload(platform, job.account_id)
                metadata["account"] = info
                if info.get("status") == "legacy_unchecked":
                    warnings.append(
                        PreflightIssue(
                            "warning",
                            "Tài khoản manual/legacy sẽ được uploader kiểm tra lại trước khi upload.",
                            "legacy_account",
                        )
                    )
            except Exception as exc:
                errors.append(PreflightIssue("error", f"Tài khoản chưa sẵn sàng: {exc}", "account_not_ready"))
        if job.account_id:
            self._check_account_limits(platform, job.account_id, warnings, errors)

        return PreflightResult(ok=not errors, warnings=warnings, errors=errors, metadata=metadata)

    def _probe_video(
        self,
        path: Path,
        platform: str,
        warnings: list[PreflightIssue],
        errors: list[PreflightIssue],
    ) -> dict[str, Any]:
        try:
            meta = self.ffmpeg.probe_video(str(path), require_audio=False)
        except (AppError, ValidationError, RuntimeError) as exc:
            errors.append(PreflightIssue("error", f"Không đọc được video bằng ffprobe: {exc}", "probe"))
            return {}
        if not meta.video_streams:
            errors.append(PreflightIssue("error", "File không có video stream.", "no_video"))
        if not meta.audio_streams:
            warnings.append(PreflightIssue("warning", "Video không có audio stream.", "no_audio"))
        if meta.duration <= 0:
            errors.append(PreflightIssue("error", "Duration video không hợp lệ.", "duration"))
        ratio = (meta.width / meta.height) if meta.height else 0
        if platform in {"tiktok", "facebook-reels"} and ratio > 1.05:
            warnings.append(PreflightIssue("warning", "Video ngang; TikTok/Facebook Reels thường cần 9:16.", "ratio"))
        if platform == "tiktok" and meta.duration > 600:
            warnings.append(
                PreflightIssue("warning", "TikTok API có thể giới hạn thời lượng theo app/account.", "duration_tiktok")
            )
        if platform == "facebook-reels" and meta.duration > 90:
            warnings.append(
                PreflightIssue("warning", "Facebook Reels thường tối ưu cho video ngắn 9:16.", "duration_facebook")
            )
        return {
            "duration": meta.duration,
            "width": meta.width,
            "height": meta.height,
            "fps": meta.fps,
            "size_bytes": path.stat().st_size,
            "video_streams": len(meta.video_streams),
            "audio_streams": len(meta.audio_streams),
        }

    def _check_text_limits(
        self,
        job: ReupJob,
        platform: str,
        warnings: list[PreflightIssue],
        errors: list[PreflightIssue],
    ) -> None:
        title_len = len(job.title or "")
        desc_len = len(job.description or "")
        tags = normalize_tags(job.tags)
        if platform == "youtube":
            if title_len > 100:
                errors.append(PreflightIssue("error", "Title YouTube vượt 100 ký tự.", "title_length"))
            if desc_len > 5000:
                errors.append(PreflightIssue("error", "Mô tả YouTube vượt 5000 ký tự.", "description_length"))
            if len(tags) > 5:
                warnings.append(PreflightIssue("warning", "YouTube nên giữ 2-4 tag/hashtag niche, tránh nhồi tag.", "tags"))
        elif platform == "tiktok":
            caption_len = len("\n".join([job.title, job.description, " ".join(f"#{tag}" for tag in tags)]))
            if caption_len > 2200:
                errors.append(PreflightIssue("error", "Caption TikTok vượt 2200 ký tự.", "caption_length"))
            if len(tags) > 5:
                warnings.append(PreflightIssue("warning", "TikTok nên giữ 3-5 hashtag niche, tránh spam tag chung.", "hashtags"))
        elif platform == "facebook-reels":
            if title_len > 255:
                warnings.append(PreflightIssue("warning", "Title Facebook khá dài.", "title_length"))
            if len(tags) > 3:
                warnings.append(PreflightIssue("warning", "Facebook nên giữ 1-3 hashtag, ưu tiên caption dễ đọc.", "hashtags"))

    def _check_schedule(self, job: ReupJob, warnings: list[PreflightIssue], errors: list[PreflightIssue]) -> None:
        if not job.schedule_time:
            return
        if parse_schedule_time(job.schedule_time) is None:
            errors.append(PreflightIssue("error", "Lịch đăng không đúng ISO datetime.", "schedule"))

    def _check_thumbnail(self, job: ReupJob, errors: list[PreflightIssue]) -> None:
        if job.thumbnail_path and not Path(job.thumbnail_path).is_file():
            errors.append(PreflightIssue("error", f"Thumbnail không tồn tại: {job.thumbnail_path}", "thumbnail"))

    def _check_duplicate(self, path: Path, job: ReupJob, warnings: list[PreflightIssue]) -> None:
        try:
            digest = video_content_hash(str(path))
        except OSError:
            return
        rows = self.database.find_uploaded_video_history(
            video_hash=digest,
            platform=job.platform,
            account_id=job.account_id,
            limit=1,
        )
        if rows:
            warnings.append(
                PreflightIssue(
                    "warning",
                    "Video này đã từng đăng lên cùng tài khoản/kênh; kiểm tra trước khi đăng lại.",
                    "duplicate",
                )
            )

    def _check_account_limits(
        self,
        platform: str,
        account_id: str,
        warnings: list[PreflightIssue],
        errors: list[PreflightIssue],
    ) -> None:
        row = self.database.get_social_account(account_id)
        if not row:
            return
        metadata = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        daily_limit = int(row.get("daily_limit") or metadata.get("daily_limit") or 0)
        posted_today = int(row.get("posted_today") or metadata.get("posted_today") or 0)
        if daily_limit <= 0:
            return
        today = datetime.now().date()
        history_count = 0
        for item in self.database.find_uploaded_video_history(platform=platform, account_id=account_id, limit=5000):
            uploaded_at = float(item.get("uploaded_at") or item.get("created_at") or 0)
            if uploaded_at and datetime.fromtimestamp(uploaded_at).date() == today:
                history_count += 1
        total = max(posted_today, history_count)
        if total >= daily_limit:
            errors.append(
                PreflightIssue("error", f"Tài khoản đã đạt giới hạn {daily_limit} video/ngày.", "daily_limit")
            )
        elif total >= max(1, daily_limit - 1):
            warnings.append(
                PreflightIssue("warning", f"Tài khoản gần đạt giới hạn ngày: {total}/{daily_limit}.", "daily_limit")
            )
