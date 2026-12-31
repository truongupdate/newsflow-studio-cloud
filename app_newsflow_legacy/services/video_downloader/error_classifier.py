"""Map raw yt-dlp / network exceptions onto user-friendly error codes.

The classifier has no yt-dlp dependency at import time; we match against the
exception's class name and message text so a missing/older yt-dlp does not
break the rest of the app.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class ClassifiedError:
    """A normalized error description shown to the user.

    Attributes:
        code: Stable identifier suitable for telemetry and i18n keys.
        title: Short Vietnamese label.
        hint: Suggested next step for the user.
    """

    code: str
    title: str
    hint: str


# Ordered patterns: first match wins. Each entry is (regex, ClassifiedError).
_PATTERNS: tuple[tuple[re.Pattern[str], ClassifiedError], ...] = (
    (
        re.compile(r"\bprivate\b", re.IGNORECASE),
        ClassifiedError(
            "private",
            "Video riêng tư",
            "Video không công khai. Hãy đăng nhập bằng cookie nếu bạn có quyền.",
        ),
    ),
    (
        re.compile(r"members[- ]only", re.IGNORECASE),
        ClassifiedError(
            "members_only",
            "Video dành cho thành viên",
            "Cần tài khoản đăng ký kênh và cookie hợp lệ.",
        ),
    ),
    (
        re.compile(
            r"this video is not available in your country|geo[- ]restricted|"
            r"not available in your",
            re.IGNORECASE,
        ),
        ClassifiedError(
            "geo_blocked",
            "Bị giới hạn khu vực",
            "Hãy bật proxy/VPN tại quốc gia hỗ trợ.",
        ),
    ),
    (
        re.compile(
            r"requested format|no video formats|format(s)? (is )?not available|"
            r"no suitable formats",
            re.IGNORECASE,
        ),
        ClassifiedError(
            "no_format",
            "Không có định dạng phù hợp",
            "Đổi mức chất lượng hoặc bỏ giới hạn FPS / codec.",
        ),
    ),
    (
        re.compile(r"video unavailable|has been removed|no longer available", re.IGNORECASE),
        ClassifiedError(
            "unavailable",
            "Video không khả dụng",
            "Video đã bị xóa hoặc bị giới hạn truy cập.",
        ),
    ),
    (
        re.compile(r"sign in to confirm|login required|cookies required", re.IGNORECASE),
        ClassifiedError(
            "login_required",
            "Cần đăng nhập",
            "Bật chế độ đọc cookie từ trình duyệt hoặc nhập cookies.txt.",
        ),
    ),
    (
        re.compile(r"ffmpeg|ffprobe", re.IGNORECASE),
        ClassifiedError(
            "missing_ffmpeg",
            "Thiếu FFmpeg",
            "Cài FFmpeg hoặc trỏ tới ffmpeg.exe trong Cài đặt nâng cao.",
        ),
    ),
    (
        re.compile(r"not a valid url|unsupported url", re.IGNORECASE),
        ClassifiedError(
            "invalid_url",
            "URL không hợp lệ",
            "Kiểm tra lại URL hoặc bản cập nhật yt-dlp.",
        ),
    ),
    (
        re.compile(r"timed out|timeout", re.IGNORECASE),
        ClassifiedError(
            "timeout",
            "Hết thời gian chờ",
            "Mạng chậm hoặc máy chủ phản hồi chậm. Thử lại sau.",
        ),
    ),
    (
        re.compile(r"proxy", re.IGNORECASE),
        ClassifiedError(
            "proxy_error",
            "Lỗi proxy",
            "Kiểm tra cấu hình proxy hoặc tắt proxy.",
        ),
    ),
    (
        re.compile(r"no space left|disk full", re.IGNORECASE),
        ClassifiedError(
            "no_space",
            "Hết dung lượng",
            "Giải phóng ổ đĩa hoặc đổi thư mục lưu.",
        ),
    ),
    (
        re.compile(r"permission denied|read-only", re.IGNORECASE),
        ClassifiedError(
            "no_permission",
            "Không có quyền ghi",
            "Chọn thư mục lưu khác hoặc chạy với quyền phù hợp.",
        ),
    ),
    (
        re.compile(r"path too long|filename too long", re.IGNORECASE),
        ClassifiedError(
            "path_too_long",
            "Đường dẫn quá dài",
            "Đặt mẫu tên file ngắn hơn hoặc dời thư mục gần ổ đĩa hơn.",
        ),
    ),
    (
        re.compile(r"postprocess|merge", re.IGNORECASE),
        ClassifiedError(
            "postprocess_failed",
            "Hậu xử lý thất bại",
            "Kiểm tra FFmpeg và codec đầu ra.",
        ),
    ),
    (
        re.compile(r"cancel|interrupt|userinterrupt", re.IGNORECASE),
        ClassifiedError(
            "cancelled",
            "Người dùng hủy",
            "Tác vụ đã được hủy theo yêu cầu.",
        ),
    ),
    (
        re.compile(r"yt-dlp.*outdated|update.*yt-dlp|please update", re.IGNORECASE),
        ClassifiedError(
            "ytdlp_outdated",
            "yt-dlp quá cũ",
            "Cập nhật yt-dlp lên bản mới nhất.",
        ),
    ),
    (
        re.compile(r"network|connection|http error|ssl|name resolution", re.IGNORECASE),
        ClassifiedError(
            "network_error",
            "Lỗi mạng",
            "Kiểm tra kết nối Internet và thử lại.",
        ),
    ),
)

_UNKNOWN = ClassifiedError(
    "unknown",
    "Lỗi không xác định",
    "Mở Nhật ký để xem chi tiết kỹ thuật.",
)


def classify_error(exc: BaseException | str) -> ClassifiedError:
    """Return a :class:`ClassifiedError` for ``exc``.

    Accepts an exception instance or a raw text message. The classifier never
    raises so callers can safely use it inside log/handler hot paths.
    """
    text = str(exc) if exc is not None else ""
    if not text:
        return _UNKNOWN
    for pattern, classified in _PATTERNS:
        if pattern.search(text):
            return classified
    return _UNKNOWN


_REDACT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(authorization\s*[:=]\s*(?:bearer\s+)?)([^\s,]+)", re.IGNORECASE),
    re.compile(r"(cookie\s*[:=]\s*)([^\s,]+)", re.IGNORECASE),
    re.compile(r"(token\s*[:=]\s*)([^\s,]+)", re.IGNORECASE),
    re.compile(r"(password\s*[:=]\s*)([^\s,]+)", re.IGNORECASE),
    re.compile(r"(api[_-]?key\s*[:=]\s*)([^\s,]+)", re.IGNORECASE),
    re.compile(r"set-cookie\s*:\s*[^\r\n]+", re.IGNORECASE),
)


def redact_sensitive(text: str) -> str:
    """Strip cookie/token/password values out of ``text`` before logging."""
    if not text:
        return text
    redacted = text
    for pattern in _REDACT_PATTERNS:
        if pattern.groups >= 2:
            redacted = pattern.sub(lambda m: f"{m.group(1)}[redacted]", redacted)
        else:
            redacted = pattern.sub("Set-Cookie: [redacted]", redacted)
    return redacted


__all__ = ["ClassifiedError", "classify_error", "redact_sensitive"]
