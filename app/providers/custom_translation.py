from __future__ import annotations

from typing import Any

import requests

from app.providers.translation_base import ChunkedCachingTranslationProvider


class CustomTranslationProvider(ChunkedCachingTranslationProvider):
    name = "custom"
    chunk_progress_message = "custom chunk"

    def __init__(self, endpoint: str, api_key: str = "", *, enable_cache: bool = True):
        super().__init__(enable_cache=enable_cache)
        self.endpoint = (endpoint or "").strip()
        self.api_key = api_key

    def validate_config(self) -> bool:
        return bool(self.endpoint)

    def _not_configured_message(self) -> str:
        return "Chua cau hinh custom translation endpoint."

    def supported_languages(self) -> list[str]:
        return ["auto"]

    def _translate_chunk_items(
        self,
        items: list[dict[str, Any]],
        source_lang: str,
        target_lang: str,
    ) -> list[dict[str, Any]]:
        return self._post_chunk(items, source_lang, target_lang)

    def _post_chunk(self, items: list[dict[str, Any]], source_lang: str, target_lang: str) -> list[dict[str, Any]]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        response = requests.post(
            self.endpoint,
            headers=headers,
            json={
                "items": items,
                "texts": [str(item.get("text") or "") for item in items],
                "source_lang": source_lang,
                "target_lang": target_lang,
            },
            timeout=120,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"Custom translation HTTP {response.status_code}: {response.text[:500]}")
        data = response.json()
        translations = data.get("translations") if isinstance(data, dict) else data
        if not isinstance(translations, list):
            raise RuntimeError("Custom translation endpoint phai tra ve list translations.")
        output: list[dict[str, Any]] = []
        for item, translation in zip(items, translations, strict=False):
            updated = dict(item)
            if isinstance(translation, dict):
                updated["translation"] = str(
                    translation.get("translation") or translation.get("text") or item.get("text") or ""
                )
            else:
                updated["translation"] = str(translation or item.get("text") or "")
            output.append(updated)
        return output
