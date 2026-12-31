"""Media upload service (priority #1).

Wraps Postiz ``POST /upload`` (multipart) and ``POST /upload-from-url``. MIME type
is validated client-side by sniffing the file's magic bytes (the Postiz backend
inspects real content, not the extension), so we fail fast before sending.
"""
from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from app.social_manager.client import PostizHttpClient
from app.social_manager.exceptions import PostizValidationError
from app.social_manager.models import MediaFile

# Postiz allowlist (verified from docs).
ALLOWED_MIME: frozenset[str] = frozenset(
    {
        "image/jpeg",
        "image/png",
        "image/gif",
        "image/webp",
        "image/avif",
        "image/bmp",
        "image/tiff",
        "video/mp4",
    }
)

ProgressCallback = Callable[[int, int, str], None]  # (done, total, filename)


def sniff_mime(path: Path) -> str:
    """Detect MIME from magic bytes (matches Postiz's content-based check).

    Returns an empty string when the type is unknown so the caller can reject it.
    """
    try:
        with open(path, "rb") as handle:
            head = handle.read(32)
    except OSError:
        return ""
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if head.startswith(b"BM"):
        return "image/bmp"
    if head[:2] in (b"II", b"MM") and head[2:4] in (b"\x2a\x00", b"\x00\x2a"):
        return "image/tiff"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    # ISO-BMFF (ftyp box) covers MP4 and AVIF; distinguish by the brand.
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"avif", b"avis"):
            return "image/avif"
        return "video/mp4"
    return ""


class MediaService:
    def __init__(self, client: PostizHttpClient) -> None:
        self.client = client

    def _validate_mime(self, path: Path) -> str:
        mime = sniff_mime(path)
        if mime not in ALLOWED_MIME:
            raise PostizValidationError(
                f"Định dạng không được Postiz hỗ trợ: {path.name} "
                f"(phát hiện '{mime or 'không xác định'}'). "
                f"Chỉ chấp nhận: {', '.join(sorted(ALLOWED_MIME))}.",
                field="file",
            )
        return mime

    def upload_file(self, path: str | Path) -> MediaFile:
        file_path = Path(path)
        if not file_path.is_file():
            raise PostizValidationError(f"Không tìm thấy file: {file_path}", field="file")
        mime = self._validate_mime(file_path)
        with open(file_path, "rb") as handle:
            files = {"file": (file_path.name, handle, mime)}
            response = self.client.post("/upload", files=files)
        return MediaFile.model_validate(response.json_body or {})

    def upload_from_url(self, url: str) -> MediaFile:
        if not str(url).lower().startswith("https://"):
            raise PostizValidationError(
                "URL media phải là HTTPS công khai để Postiz tải về.", field="url"
            )
        response = self.client.post("/upload-from-url", json={"url": url})
        return MediaFile.model_validate(response.json_body or {})

    def upload_many(
        self,
        paths: list[str | Path],
        *,
        max_workers: int = 3,
        on_progress: ProgressCallback | None = None,
    ) -> list[MediaFile]:
        """Upload multiple files with bounded concurrency, preserving input order."""
        items = [Path(p) for p in paths]
        # Validate all up front so a bad file fails before any network call.
        for item in items:
            if not item.is_file():
                raise PostizValidationError(f"Không tìm thấy file: {item}", field="file")
            self._validate_mime(item)

        total = len(items)
        results: list[MediaFile | None] = [None] * total
        done = 0
        workers = max(1, min(max_workers, total or 1))
        with ThreadPoolExecutor(max_workers=workers) as executor:
            future_to_index = {
                executor.submit(self.upload_file, item): index for index, item in enumerate(items)
            }
            for future in as_completed(future_to_index):
                index = future_to_index[future]
                results[index] = future.result()
                done += 1
                if on_progress is not None:
                    on_progress(done, total, items[index].name)
        return [r for r in results if r is not None]
