from __future__ import annotations

from collections.abc import Iterable

from app.core.models.errors import ProviderError, ValidationError
from app.core.models.media import MediaMetadata
from app.core.providers.import_provider import ImportProvider


class ImportProviderService:
    def __init__(self, providers: Iterable[ImportProvider]):
        self.providers = list(providers)

    def import_source(self, source: str) -> MediaMetadata:
        source = (source or "").strip()
        if not source:
            raise ValidationError("Chưa chọn nguồn video")
        for provider in self.providers:
            if provider.can_import(source):
                return provider.import_source(source)
        raise ProviderError("Không có provider nhập nào xử lý được nguồn này")

    def provider_names(self) -> list[str]:
        return [provider.name for provider in self.providers]
