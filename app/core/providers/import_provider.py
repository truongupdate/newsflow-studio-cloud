from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from urllib.parse import urlparse

from app.core.models.errors import ProviderError, ValidationError
from app.core.models.media import MediaMetadata
from app.core.services.ffmpeg_service import FfmpegService


class ImportProvider(ABC):
    name: str

    @abstractmethod
    def can_import(self, source: str) -> bool:
        raise NotImplementedError

    @abstractmethod
    def import_source(self, source: str) -> MediaMetadata:
        raise NotImplementedError


class LocalImportProvider(ImportProvider):
    name = "local"

    def __init__(self, ffmpeg_service: FfmpegService):
        self.ffmpeg_service = ffmpeg_service

    def can_import(self, source: str) -> bool:
        parsed = urlparse(source)
        return bool(source) and parsed.scheme not in {"http", "https"}

    def import_source(self, source: str) -> MediaMetadata:
        path = Path(source).expanduser()
        if not path.exists() or not path.is_file():
            raise ValidationError(f"File video trong máy không tồn tại: {source}")
        self.ffmpeg_service.validate_input_file(str(path), known_media_only=True, min_size_bytes=1)
        metadata = self.ffmpeg_service.probe(str(path))
        self.ffmpeg_service.validate_media_metadata(metadata, require_video=True)
        return metadata


class UrlImportProvider(ImportProvider):
    """Placeholder URL provider.

    URL import is intentionally isolated so only sources the user has rights to
    download/process can be enabled later via yt-dlp or another provider.
    """

    name = "url"

    def can_import(self, source: str) -> bool:
        parsed = urlparse(source)
        return parsed.scheme in {"http", "https"}

    def import_source(self, source: str) -> MediaMetadata:
        raise ProviderError(
            "Provider nhập URL chưa được bật. Hãy dùng file trong máy hoặc thêm provider hợp lệ với quyền sử dụng nội dung."
        )
