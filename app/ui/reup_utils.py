"""Shared constants and pure helper functions for the Reup UI.

Extracted from ``reup_tab.py`` to keep that module focused on widget wiring.
These helpers are intentionally free of any dependency on the heavy
``ReupTab`` / ``ReupPlatformPageBase`` classes so they can be reused safely.
"""

from __future__ import annotations

import json
import re
import shlex
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtWidgets import QComboBox

from app.core.reup.models import normalize_platform

VIDEO_FILTER = "Video (*.mp4 *.mov *.mkv *.avi *.webm *.m4v);;All files (*.*)"
IMAGE_FILTER = "Image (*.jpg *.jpeg *.png *.webp);;All files (*.*)"
SUBTITLE_FILTER = "Subtitle (*.srt *.ass *.ssa);;All files (*.*)"

MAP_CHECK = 0
MAP_VIDEO = 1
MAP_CHANNEL = 2
MAP_PLATFORM = 3
MAP_TITLE = 4
MAP_DESCRIPTION = 5
MAP_TAGS = 6
MAP_THUMBNAIL = 7
MAP_PRIVACY = 8
MAP_SCHEDULE = 9
MAP_STATUS = 10
MAP_PROGRESS = 11
MAP_ERROR = 12
MAP_LINK = 13
MAP_COLUMNS = 14

FOLDER_NAME = 0
FOLDER_SIZE = 1
FOLDER_DURATION = 2
FOLDER_RESOLUTION = 3
FOLDER_CREATED = 4
FOLDER_STATUS = 5


def _platform_label(platform: str) -> str:
    value = normalize_platform(platform)
    if value == "youtube":
        return "YouTube"
    if value == "tiktok":
        return "TikTok"
    if value == "facebook-reels":
        return "Facebook Reels"
    return platform


def _account_guide_text(platform: str) -> str:
    value = normalize_platform(platform)
    if value == "youtube":
        return (
            "Hướng dẫn YouTube: tạo OAuth Client loại Desktop/Web trong Google Cloud, bật YouTube Data API, "
            "điền Client ID và Client secret rồi bấm Đăng nhập OAuth. App sẽ mở trình duyệt, bạn chọn kênh, "
            "đồng ý quyền youtube.upload; token refresh sẽ được lưu cục bộ. Sau đó bấm Lấy thông tin để đọc tên kênh."
        )
    if value == "tiktok":
        return (
            "Hướng dẫn TikTok: dùng app TikTok for Developers đã được cấp Content Posting API, lấy user_access_token "
            "có scope video.publish rồi dán vào Access token. TikTok không dùng mật khẩu/cookie trong luồng API chính thức. "
            "Bấm Lấy thông tin để app gọi creator_info/query và kiểm tra quyền đăng."
        )
    if value == "facebook-reels":
        return (
            "Hướng dẫn Facebook Reels: dùng Meta App/Page access token, không dùng cookie cá nhân. Cần Page ID và Page access token "
            "có quyền phù hợp với Page/Reels publishing. Điền Graph version nếu cần, rồi bấm Lấy thông tin để đọc tên Page."
        )
    return "Điền token/API credential theo nền tảng, bấm Kiểm tra tài khoản hoặc Lấy thông tin trước khi đăng."


def _format_account_info(data: dict[str, Any]) -> str:
    if not data:
        return "chưa kiểm tra"
    parts = []
    display_name = str(data.get("display_name") or data.get("name") or "").strip()
    if display_name:
        parts.append(display_name)
    for key, label in [
        ("channel_id", "channel"),
        ("page_id", "page"),
        ("username", "username"),
        ("custom_url", "custom URL"),
        ("link", "link"),
        ("country", "country"),
    ]:
        value = str(data.get(key) or "").strip()
        if value:
            parts.append(f"{label}: {value}")
    max_duration = data.get("max_video_duration")
    if max_duration:
        parts.append(f"max duration: {max_duration}s")
    return " | ".join(parts) if parts else ("hợp lệ" if data.get("ok") else "chưa có thông tin")


def _format_time(timestamp: float) -> str:
    if not timestamp:
        return ""
    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")


def _format_duration(value: float) -> str:
    total_seconds = max(int(round(float(value or 0))), 0)
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def _format_size(value: int) -> str:
    size = max(int(value or 0), 0)
    units = ["B", "KB", "MB", "GB", "TB"]
    amount = float(size)
    for unit in units:
        if amount < 1024 or unit == units[-1]:
            return f"{amount:.1f} {unit}" if unit != "B" else f"{int(amount)} B"
        amount /= 1024.0
    return f"{size} B"


def _sanitize_filename_text(value: str) -> str:
    cleaned = re.sub(r"[^\w\s.-]+", " ", str(value or ""), flags=re.UNICODE)
    cleaned = re.sub(r"[_-]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned or "video"


def _folder_display_title(path: str, *, sanitize: bool = False) -> str:
    stem = Path(str(path or "")).stem
    return _sanitize_filename_text(stem) if sanitize else stem


def _set_combo_data(combo: QComboBox, value: object) -> None:
    index = combo.findData(value)
    if index >= 0:
        combo.setCurrentIndex(index)


def _parse_command(value: str) -> list[str]:
    value = value.strip()
    if not value:
        return []
    if value.startswith("["):
        parsed = json.loads(value)
        if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
            raise ValueError("local_command JSON phải là list string.")
        return parsed
    return shlex.split(value, posix=False)


def _format_command(value: object) -> str:
    if isinstance(value, list):
        return " ".join(str(item) for item in value)
    return str(value or "")
