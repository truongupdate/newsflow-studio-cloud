from __future__ import annotations

import logging
import time
from typing import Any

from app.providers.translation_base import (
    CachedTranslationMixin,
    ProgressCallback,
    TranslationProgress,
    TranslationProvider,
    chunked,
    emit_progress,
    lines_per_minute,
    normalize_language_code,
)

logger = logging.getLogger("ai_video_factory.translation.google_web")


class GoogleWebTranslationProvider(CachedTranslationMixin, TranslationProvider):
    name = "google_web"
    endpoint = "https://translate.googleapis.com/translate_a/single"
    batch_delimiter = "###REVIEWPHIM_LINE###"

    def __init__(self, *, timeout: int = 20, batch_size: int = 35, enable_cache: bool = True):
        super().__init__(enable_cache=enable_cache)
        self.timeout = max(5, int(timeout or 20))
        self.batch_size = max(1, min(50, int(batch_size or 35)))

    def validate_config(self) -> bool:
        try:
            import requests  # noqa: F401
        except ImportError:
            return False
        return True

    def supported_languages(self) -> list[str]:
        return ["auto", "ar", "de", "en", "es", "fr", "id", "ja", "ko", "ru", "th", "vi", "zh"]

    def _translate_uncached_texts(
        self,
        texts: list[str],
        source_lang: str,
        target_lang: str,
        progress_callback: ProgressCallback | None = None,
    ) -> list[str]:
        source = _google_language_code(source_lang, source=True)
        target = _google_language_code(target_lang, source=False)
        if source == target and source != "auto":
            return list(texts)

        output: list[str] = []
        started = time.monotonic()
        batches = list(chunked(texts, self.batch_size))
        total = len(texts)
        for batch_index, batch in enumerate(batches, start=1):
            output.extend(self._translate_batch(batch, source, target))
            emit_progress(
                progress_callback,
                TranslationProgress(
                    engine=self.name,
                    done=len(output),
                    total=total,
                    chunk=batch_index,
                    total_chunks=len(batches),
                    lines_per_minute=lines_per_minute(len(output), started),
                    message=f"google batch {batch_index}/{len(batches)}",
                ),
            )
        return output

    def _translate_batch(self, texts: list[str], source: str, target: str) -> list[str]:
        translated_texts = [""] * len(texts)
        non_empty = [(index, text) for index, text in enumerate(texts) if str(text or "").strip()]
        if not non_empty:
            return translated_texts
        if len(non_empty) == 1:
            index, text = non_empty[0]
            translated_texts[index] = self._request_translate(text, source, target)
            return translated_texts

        joined = f"\n{self.batch_delimiter}\n".join(text for _index, text in non_empty)
        translated_joined = self._request_translate(joined, source, target)
        parts = [part.strip() for part in translated_joined.split(self.batch_delimiter)]
        if len(parts) != len(non_empty):
            logger.warning("Google web did not preserve delimiter; retrying line by line.")
            parts = [self._request_translate(text, source, target) for _index, text in non_empty]

        for (index, _text), translated in zip(non_empty, parts, strict=False):
            translated_texts[index] = translated
        return translated_texts

    def _request_translate(self, text: str, source: str, target: str) -> str:
        try:
            import requests
        except ImportError as exc:
            raise RuntimeError("Chua cai requests de dung Google web translate.") from exc

        response = requests.get(
            self.endpoint,
            params={
                "client": "gtx",
                "sl": source,
                "tl": target,
                "dt": "t",
                "q": text,
            },
            timeout=self.timeout,
        )
        response.raise_for_status()
        data: Any = response.json()
        translated = "".join(part[0] for part in data[0] if part and part[0])
        if not translated.strip():
            raise RuntimeError("Google web translate khong tra ve noi dung.")
        return translated.strip()


def _google_language_code(language: str, *, source: bool) -> str:
    code = normalize_language_code(language)
    if source and code in {"", "auto"}:
        return "auto"
    if code == "zh":
        return "zh-CN"
    return code or ("auto" if source else "vi")
