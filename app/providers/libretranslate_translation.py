from __future__ import annotations

import time

import requests

from app.providers.translation_base import (
    CachedTranslationMixin,
    ProgressCallback,
    TranslationProgress,
    TranslationProvider,
    emit_progress,
    normalize_language_code,
)


class LibreTranslateProvider(CachedTranslationMixin, TranslationProvider):
    name = "libretranslate"

    def __init__(self, base_url: str = "http://127.0.0.1:5000", api_key: str = "", *, enable_cache: bool = True):
        super().__init__(enable_cache=enable_cache)
        self.base_url = (base_url or "http://127.0.0.1:5000").strip().rstrip("/")
        self.api_key = api_key

    def validate_config(self) -> bool:
        try:
            response = requests.get(f"{self.base_url}/languages", timeout=5)
        except requests.RequestException:
            return False
        return response.status_code < 400

    def supported_languages(self) -> list[str]:
        response = requests.get(f"{self.base_url}/languages", timeout=10)
        if response.status_code >= 400:
            return []
        data = response.json()
        return [str(item.get("code")) for item in data if isinstance(item, dict) and item.get("code")]

    def _translate_uncached_texts(
        self,
        texts: list[str],
        source_lang: str,
        target_lang: str,
        progress_callback: ProgressCallback | None = None,
    ) -> list[str]:
        source_code = normalize_language_code(source_lang) or "auto"
        target_code = normalize_language_code(target_lang)
        output: list[str] = []
        for text in texts:
            output.append(self._translate_one(str(text or ""), source_code, target_code))
            emit_progress(
                progress_callback,
                TranslationProgress(engine=self.name, done=len(output), total=len(texts), message="libretranslate"),
            )
        return output

    def _translate_one(self, text: str, source_code: str, target_code: str) -> str:
        payload = {
            "q": text,
            "source": source_code or "auto",
            "target": target_code,
            "format": "text",
        }
        if self.api_key:
            payload["api_key"] = self.api_key
        last_error = ""
        for attempt in range(1, 4):
            try:
                response = requests.post(f"{self.base_url}/translate", json=payload, timeout=60)
            except requests.RequestException as exc:
                last_error = str(exc)
                time.sleep(0.6 * attempt)
                continue
            if response.status_code < 400:
                data = response.json()
                return str(data.get("translatedText") or text)
            last_error = f"HTTP {response.status_code}: {response.text[:300]}"
            time.sleep(0.6 * attempt)
        raise RuntimeError(f"LibreTranslate local API loi: {last_error}")
