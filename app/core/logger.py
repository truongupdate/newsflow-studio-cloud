from __future__ import annotations

import logging
import sys
from pathlib import Path

from app.core.config import LOG_DIR, ensure_app_dirs


def batch_job_log_path(job_id: str) -> Path:
    ensure_app_dirs()
    safe = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in str(job_id)).strip("_")
    target = LOG_DIR / "batch" / f"{safe or 'job'}.log"
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def append_batch_job_log(job_id: str, message: str) -> Path:
    target = batch_job_log_path(job_id)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(str(message).rstrip() + "\n")
    return target


def append_batch_job_log_lines(job_id: str, lines: list[str]) -> Path:
    """Append many log lines in a single file open to reduce I/O churn.

    Used by BatchQueue to flush a buffered batch of log lines at once instead of
    opening/closing the file per line during dense progress reporting.
    """
    target = batch_job_log_path(job_id)
    if not lines:
        return target
    payload = "".join(str(line).rstrip() + "\n" for line in lines)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(payload)
    return target


def structured_log_path(name: str) -> Path:
    """Đường dẫn file log có cấu trúc (JSONL) song song với log text.

    Mỗi dòng là một JSON object để công cụ/ UI parse được, không thay thế log
    text "[auto] ..." hiện có.
    """
    ensure_app_dirs()
    safe = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in str(name)).strip("_")
    target = LOG_DIR / "structured" / f"{safe or 'events'}.jsonl"
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def append_structured_event(name: str, event: dict) -> Path:
    """Ghi một sự kiện có cấu trúc dưới dạng một dòng JSON (JSONL).

    Bổ sung timestamp ISO-8601 nếu chưa có. Lỗi I/O được nuốt êm để việc đo lường
    không làm hỏng luồng chính.
    """
    import json
    from datetime import UTC, datetime

    target = structured_log_path(name)
    payload = dict(event)
    payload.setdefault("ts", datetime.now(UTC).isoformat())
    try:
        with target.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except OSError:
        pass
    return target


def setup_app_logging(log_file: Path | None = None) -> logging.Logger:
    """Configure app and developer logs without assuming a writable install folder."""
    ensure_app_dirs()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    target = log_file or LOG_DIR / "app.log"
    target.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("ai_video_factory")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    logger.propagate = False

    formatter = logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    file_handler = logging.FileHandler(target, encoding="utf-8")
    file_handler.setFormatter(formatter)
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    logger.addHandler(stream_handler)
    logging.getLogger().handlers.clear()
    logging.getLogger().addHandler(file_handler)
    logging.getLogger().addHandler(stream_handler)
    logging.getLogger().setLevel(logging.INFO)
    return logger


def user_error(job_id: str, step: str, reason: str, hint: str = "") -> str:
    if hint:
        return f"Job {job_id} lỗi ở bước {step}: {reason}. Gợi ý: {hint}"
    return f"Job {job_id} lỗi ở bước {step}: {reason}"
