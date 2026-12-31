from __future__ import annotations

import logging
import random
import time
from pathlib import Path

import requests

from app.providers.tts_base import safe_error as _safe_text

logger = logging.getLogger(__name__)


class CustomTtsProvider:
    name = "custom"

    def __init__(self, endpoint: str, api_key: str = "", *, timeout: int = 180, max_retries: int = 3):
        self.endpoint = endpoint
        self.api_key = api_key
        self.timeout = max(15, int(timeout or 180))
        self.max_retries = max(1, int(max_retries or 3))

    def synthesize(self, text: str, output_path: str, **kwargs) -> str:
        if not self.endpoint:
            raise RuntimeError("Chưa cấu hình Custom TTS endpoint.")
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        last_error: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                response = requests.post(
                    self.endpoint,
                    json={"text": text, **kwargs},
                    headers=headers,
                    timeout=self.timeout,
                )
                if response.status_code in {429, 500, 502, 503, 504}:
                    raise RuntimeError(f"Custom TTS HTTP {response.status_code}: {_safe_text(response.text)}")
                if response.status_code >= 400:
                    raise RuntimeError(f"Custom TTS HTTP {response.status_code}: {_safe_text(response.text)}")
                output.write_bytes(response.content)
                if output.exists() and output.stat().st_size > 128:
                    return output_path
                raise RuntimeError("Custom TTS không trả audio hợp lệ")
            except Exception as exc:
                last_error = exc
                try:
                    output.unlink(missing_ok=True)
                except OSError:
                    # Dọn file output lỗi giữa các lần retry là best-effort;
                    # bỏ qua lỗi filesystem để vẫn thử lại/đưa ra lỗi gốc.
                    pass
                if attempt >= self.max_retries or not _retryable_error(exc):
                    break
                delay = _retry_backoff_seconds(attempt)
                logger.info(
                    "Custom TTS retry %s/%s chars=%s sleep=%.2fs reason=%s",
                    attempt,
                    self.max_retries,
                    len(str(text or "")),
                    delay,
                    _safe_text(str(exc)),
                )
                time.sleep(delay)
        raise RuntimeError(
            f"Custom TTS thất bại sau {self.max_retries} lần thử: {_safe_text(str(last_error))}"
        ) from last_error


def _retryable_error(exc: Exception) -> bool:
    text = str(exc)
    return (
        isinstance(exc, requests.RequestException)
        or "HTTP 429" in text
        or "HTTP 500" in text
        or "HTTP 502" in text
        or "HTTP 503" in text
        or "HTTP 504" in text
        or "audio hợp lệ" in text
    )


def _retry_backoff_seconds(attempt: int, *, base: float = 1.0, cap: float = 10.0, jitter: float = 0.5) -> float:
    delay = min(cap, base * (2 ** max(0, int(attempt) - 1)))
    return delay + random.uniform(0.0, jitter)
