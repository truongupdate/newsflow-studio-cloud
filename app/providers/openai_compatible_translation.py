from __future__ import annotations

import hashlib
import json
import os
import re
import time
from typing import Any

import requests

from app.core.services.groq_translation_service import (
    DEFAULT_BALANCED_MODELS,
    DEFAULT_FALLBACK_MODELS,
    DEFAULT_FAST_MODELS,
    DEFAULT_QUALITY_MODELS,
    GROQ_DEFAULT_BASE_URL,
    GROQ_DEFAULT_MODEL,
    GROQ_DEFAULT_REQUEST_TIMEOUT,
    GROQ_TRANSLATION_PROMPT_VERSION,
    GroqTranslationService,
    load_groq_config,
    normalize_groq_translation_model,
)
from app.core.subtitle import SubtitleDocument, SubtitleLine, clean_subtitle_text, ms_to_srt_time, srt_time_to_ms
from app.providers.translation_base import (
    HARD_SUBTITLE_LOCALIZATION_GUIDANCE,
    CachedTranslationMixin,
    ProgressCallback,
    TranslationProgress,
    TranslationProvider,
    build_subtitle_translation_prompt,
    chunked,
    contains_cjk,
    emit_progress,
    extract_structured_translation_entries,
    looks_garbled_translation,
    looks_incomplete_vietnamese_translation,
    looks_romanized_cjk_text,
    normalize_language_code,
    strip_json_fence,
)

GROQ_TRANSLATION_MODELS = list(
    dict.fromkeys([*DEFAULT_QUALITY_MODELS, *DEFAULT_BALANCED_MODELS, *DEFAULT_FAST_MODELS, *DEFAULT_FALLBACK_MODELS])
)
GROQ_NON_ZH_PREFERRED_MODELS = list(
    dict.fromkeys([*DEFAULT_QUALITY_MODELS, *DEFAULT_BALANCED_MODELS, *DEFAULT_FAST_MODELS, *DEFAULT_FALLBACK_MODELS])
)
NINEROUTER_DEFAULT_BASE_URL = "https://api.trannhatcse.tokyo/v1"
NINEROUTER_DEFAULT_MODEL = "cx/gpt-5.4"
NINEROUTER_AUTO_MODEL = "auto"
NINEROUTER_LOCAL_DEFAULT_BASE_URL = "http://localhost:20128/v1"
NINEROUTER_LOCAL_DEFAULT_MODEL = "cx/gpt-5.5"
OPENAI_COMPATIBLE_TRANSLATION_PROMPT_VERSION = (
    f"{GROQ_TRANSLATION_PROMPT_VERSION}_api_contextual_natural_v4_structured_vi"
)
NINEROUTER_FAST_FULL_DOCUMENT_MAX_LINES = 120
NINEROUTER_FAST_CHUNK_LINES = 90
NINEROUTER_COMPACT_STT_FAST_MODELS = [
    NINEROUTER_DEFAULT_MODEL,
]
NINEROUTER_ALL_MODELS = [
    "cx/gpt-5.4",
    "cx/gpt-5.5",
    "cx/gpt-5.3-codex",
    "cx/gpt-5.3-codex-xhigh",
    "cx/gpt-5.3-codex-high",
    "cx/gpt-5.3-codex-low",
    "cx/gpt-5.3-codex-none",
    "cx/gpt-5.3-codex-spark",
    "cx/gpt-5.1-codex-mini",
    "cx/gpt-5.1-codex-mini-high",
    "cx/gpt-5.2-codex",
    "cx/gpt-5.2",
    "cx/gpt-5.1-codex-max",
    "cx/gpt-5.1-codex",
    "cx/gpt-5.1",
    "cx/gpt-5-codex",
    "cx/gpt-5-codex-mini",
    "cx/gpt-5.4-image",
    "cx/gpt-5.3-image",
]
NINEROUTER_SAFE_TEXT_MODELS = [
    NINEROUTER_DEFAULT_MODEL,
    "cx/gpt-5.5",
]
NINEROUTER_MODEL_CANDIDATES = [model for model in NINEROUTER_SAFE_TEXT_MODELS if model in NINEROUTER_ALL_MODELS]
WIRE_CHAT_COMPLETIONS = "chat_completions"
WIRE_RESPONSES = "responses"


class OpenAICompatibleTranslationProvider(CachedTranslationMixin, TranslationProvider):
    """Translation provider for OpenAI-compatible chat/completions or responses endpoints."""

    name = "openai_compatible"

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        *,
        enable_cache: bool = True,
        smooth_vietnamese: bool = True,
        timeout: int | None = None,
        translation_mode: str = "auto",
        batch_size: int = 50,
        batch_overlap: int = 5,
        min_batch_size: int = 10,
        max_retry_per_batch: int = 5,
        max_concurrency: int = 1,
        use_context_translation: bool = True,
        use_translation_cache: bool = True,
        auto_model_fallback: bool = True,
        auto_repair_batches: bool = True,
        wire_api: str = WIRE_CHAT_COMPLETIONS,
    ):
        super().__init__(enable_cache=enable_cache)
        self.api_key = (api_key or "").strip()
        self.base_url = ((base_url or "").strip() or GROQ_DEFAULT_BASE_URL).rstrip("/")
        self.model = (model or "").strip()
        self.is_groq = "groq.com" in self.base_url.lower()
        if self.is_groq:
            self.model = normalize_groq_translation_model(self.model)
        self.wire_api = _normalize_wire_api(wire_api)
        base_url_lower = self.base_url.lower()
        self.is_local_ninerouter = (
            "localhost" in base_url_lower or "127.0.0.1" in base_url_lower
        ) and self.wire_api == WIRE_RESPONSES
        self.is_ninerouter = "api.trannhatcse.tokyo" in base_url_lower or self.wire_api == WIRE_RESPONSES
        if self.is_groq:
            self.name = "groq"
        elif self.is_local_ninerouter:
            self.name = "ninerouter_local"
            if not self.model:
                self.model = NINEROUTER_LOCAL_DEFAULT_MODEL
        elif self.is_ninerouter:
            self.name = "ninerouter"
            if not self.model:
                self.model = NINEROUTER_AUTO_MODEL
        self.prompt_version = (
            GROQ_TRANSLATION_PROMPT_VERSION if self.is_groq else OPENAI_COMPATIBLE_TRANSLATION_PROMPT_VERSION
        )
        self.cache_identity = f"{self.name}:{self.base_url}:{self.model}:{self.wire_api}:{self.prompt_version}"
        self.smooth_vietnamese = smooth_vietnamese
        self.force_full_document_translation = self.is_groq or self.is_ninerouter
        self.last_provider_name = self.name
        self.last_model_used = ""
        self.last_context_model = ""
        self._ninerouter_verified_model = ""
        self._runtime_on_log: Any = None
        self._groq_service: GroqTranslationService | None = None
        self.translation_mode = (translation_mode or "auto").strip().lower()
        self.groq_batch_size = max(1, int(batch_size or 1))
        self.batch_overlap = max(0, int(batch_overlap or 0))
        self.min_batch_size = max(1, int(min_batch_size or 1))
        self.max_retry_per_batch = max(1, int(max_retry_per_batch or 1))
        self.max_concurrency = max(1, int(max_concurrency or 1))
        self.use_context_translation = bool(use_context_translation)
        self.use_translation_cache = bool(use_translation_cache)
        self.auto_model_fallback = bool(auto_model_fallback)
        self.auto_repair_batches = bool(auto_repair_batches)
        ninerouter_local_env_timeout = (
            os.getenv("NINEROUTER_LOCAL_TRANSLATION_TIMEOUT", "").strip() if self.is_local_ninerouter else ""
        )
        ninerouter_env_timeout = os.getenv("NINEROUTER_TRANSLATION_TIMEOUT", "").strip() if self.is_ninerouter else ""
        env_timeout = (
            ninerouter_local_env_timeout or ninerouter_env_timeout or os.getenv("AI_TRANSLATION_TIMEOUT", "").strip()
        )
        if self.is_local_ninerouter:
            default_timeout = 600
        elif self.is_ninerouter:
            default_timeout = 240
        elif self.is_groq:
            default_timeout = GROQ_DEFAULT_REQUEST_TIMEOUT
        else:
            default_timeout = 120
        timeout_value = env_timeout or timeout or default_timeout
        try:
            parsed_timeout = int(timeout_value)
        except (TypeError, ValueError):
            parsed_timeout = default_timeout
        if self.is_local_ninerouter:
            timeout_cap = 1800
        elif self.is_groq:
            timeout_cap = 600
        else:
            timeout_cap = 300
        self.timeout = max(10, min(timeout_cap, parsed_timeout))

    def validate_config(self) -> bool:
        if self.is_groq:
            return bool(self.api_key and self.base_url)
        if self.is_local_ninerouter:
            return bool(self.base_url)
        if self.is_ninerouter:
            return bool(self.api_key and self.base_url)
        return bool(self.api_key and self.base_url and self.model)

    def supported_languages(self) -> list[str]:
        return ["auto", "ar", "de", "en", "es", "fr", "id", "ja", "ko", "ru", "th", "vi", "zh"]

    def check_connection(self) -> dict[str, Any]:
        if not self.validate_config():
            raise RuntimeError("Chưa nhập API key/base URL/model cho API dịch.")
        response = requests.get(
            f"{self.base_url}/models",
            headers={"Authorization": f"Bearer {self.api_key}"},
            timeout=30,
        )
        if self.wire_api == WIRE_RESPONSES and response.status_code in {404, 405}:
            return {
                "ok": True,
                "base_url": self.base_url,
                "model": self.model,
                "model_found": False,
                "model_count": 0,
                "models_endpoint": "unsupported",
            }
        if response.status_code >= 400:
            raise RuntimeError(f"Translation API HTTP {response.status_code}: {response.text[:500]}")
        data = response.json()
        models = data.get("data") if isinstance(data, dict) else []
        model_ids = [str(item.get("id") or "") for item in models if isinstance(item, dict)]
        return {
            "ok": True,
            "base_url": self.base_url,
            "model": self._display_model_name(),
            "model_found": self._configured_model_name() in model_ids
            if self._configured_model_name()
            else bool(model_ids),
            "model_count": len(model_ids),
        }

    def _translate_uncached_texts(
        self,
        texts: list[str],
        source_lang: str,
        target_lang: str,
        progress_callback: ProgressCallback | None = None,
    ) -> list[str]:
        if self.is_groq:
            items = [
                {
                    "index": index + 1,
                    "start_ms": index * 1000,
                    "end_ms": index * 1000 + 900,
                    "text": text,
                }
                for index, text in enumerate(texts)
            ]
            translated = self._groq_runtime().translate_srt_items(
                items,
                source_lang,
                target_lang,
                chunk_size=max(1, len(items)) if len(items) > 1 else self.groq_batch_size,
                progress_callback=progress_callback,
                on_log=self._runtime_on_log,
            )
            self._update_groq_runtime_metadata()
            return [str(item.get("translation") or texts[index]) for index, item in enumerate(translated)]
        items = [{"index": index + 1, "text": text} for index, text in enumerate(texts)]
        translated = self.translate_srt_items(
            items,
            source_lang,
            target_lang,
            chunk_size=max(1, len(items)),
            progress_callback=progress_callback,
        )
        return [str(item.get("translation") or texts[index]) for index, item in enumerate(translated)]

    def translate_srt_items(
        self,
        items: list[dict[str, Any]],
        source_lang: str,
        target_lang: str,
        chunk_size: int = 30,
        progress_callback: ProgressCallback | None = None,
    ) -> list[dict[str, Any]]:
        if not self.validate_config():
            raise RuntimeError("Chưa nhập API key/base URL/model cho API dịch.")
        if self.is_groq:
            translated = self._groq_runtime().translate_srt_items(
                items,
                source_lang,
                target_lang,
                chunk_size=chunk_size or self.groq_batch_size,
                progress_callback=progress_callback,
                on_log=self._runtime_on_log,
            )
            self._update_groq_runtime_metadata()
            return translated

        video_context = _build_video_context_from_items(items)
        cache_namespace = self._cache_namespace(video_context)
        output_by_position: dict[int, dict[str, Any]] = {}
        missing_by_cache_key: dict[str, tuple[dict[str, Any], str, list[int]]] = {}
        for position, item in enumerate(items):
            text = str(item.get("text") or "")
            if not text:
                output_by_position[position] = {**item, "translation": ""}
                continue
            cache_source_text = _cache_source_text(item)
            cached = self.cache.get(cache_namespace, source_lang, target_lang, cache_source_text)
            if cached is None or not _is_usable_provider_translation(text, cached, target_lang):
                dedupe_key = " ".join(cache_source_text.split())
                if dedupe_key in missing_by_cache_key:
                    missing_by_cache_key[dedupe_key][2].append(position)
                else:
                    missing_by_cache_key[dedupe_key] = (item, cache_source_text, [position])
                continue
            output_by_position[position] = {**item, "translation": cached}

        missing = [
            (positions, item, cache_source_text) for item, cache_source_text, positions in missing_by_cache_key.values()
        ]
        chunks = list(chunked(missing, max(1, chunk_size)))
        started = time.monotonic()
        for chunk_index, chunk in enumerate(chunks, start=1):
            position_groups = [positions for positions, _item, _cache_source_text in chunk]
            chunk_items = [item for _positions, item, _cache_source_text in chunk]
            cache_source_texts = [cache_source_text for _positions, _item, cache_source_text in chunk]
            translated_items = self._post_api_chunk_with_line_repair(
                chunk_items,
                source_lang,
                target_lang,
                video_context=video_context,
            )
            for positions, source_item, cache_source_text, translated_item in zip(
                position_groups,
                chunk_items,
                cache_source_texts,
                translated_items,
                strict=False,
            ):
                translated_text = str(translated_item.get("translation") or source_item.get("text") or "")
                for position in positions:
                    output_by_position[position] = {**items[position], "translation": translated_text}
                self.cache.set(
                    cache_namespace,
                    source_lang,
                    target_lang,
                    cache_source_text,
                    translated_text,
                )
            done = len(output_by_position)
            elapsed = max(0.001, time.monotonic() - started)
            emit_progress(
                progress_callback,
                TranslationProgress(
                    engine=self.name,
                    done=done,
                    total=len(items),
                    chunk=chunk_index,
                    total_chunks=len(chunks),
                    lines_per_minute=done / elapsed * 60.0,
                    message="api chunk",
                ),
            )
        return [
            output_by_position.get(position, {**item, "translation": str(item.get("text") or "")})
            for position, item in enumerate(items)
        ]

    def translate_document(
        self,
        document: SubtitleDocument,
        *,
        target_language: str,
        source_language: str,
        on_progress: Any = None,
        on_log: Any = None,
        should_cancel: Any = None,
        wait_if_paused: Any = None,
        chunk_size: int | None = None,
        mode: Any = None,
        length_policy: str = "",
    ) -> SubtitleDocument:
        mode_label = str(getattr(mode, "value", mode) or self.translation_mode or "").strip()
        items = [
            {
                "index": line.index,
                "start_ms": line.start_ms,
                "end_ms": line.end_ms,
                "text": line.text,
                "rewrite_mode": mode_label,
                "length_policy": str(length_policy or ""),
            }
            for line in document.lines
        ]
        if self.is_ninerouter:
            return self._translate_ninerouter_document_fast(
                items,
                document,
                target_language=target_language,
                source_language=source_language,
                on_progress=on_progress,
                on_log=on_log,
                should_cancel=should_cancel,
                wait_if_paused=wait_if_paused,
            )
        if self.is_groq:
            runtime = self._groq_runtime()
            runtime.bind_runtime_callbacks(on_log=on_log or self._runtime_on_log)
            translated = runtime.translate_document(
                document,
                target_language=target_language,
                source_language=source_language,
                progress_callback=on_progress,
                on_log=on_log or self._runtime_on_log,
                should_cancel=should_cancel,
                wait_if_paused=wait_if_paused,
                batch_size=chunk_size or self.groq_batch_size,
            )
            self._update_groq_runtime_metadata()
            return translated
        effective_chunk_size = max(1, len(items)) if self.is_ninerouter else (chunk_size or max(1, len(items)))
        if self.is_ninerouter and callable(on_log):
            on_log(f"[ninerouter] dich nguyen SRT/document trong 1 request, lines={len(items)}")
        translated_items = self.translate_srt_items(
            items,
            source_language,
            target_language,
            chunk_size=effective_chunk_size,
            progress_callback=on_progress,
        )
        lines = [
            SubtitleLine(
                index=int(item.get("index") or line.index),
                start_ms=int(item.get("start_ms") or line.start_ms),
                end_ms=int(item.get("end_ms") or line.end_ms),
                text=line.text,
                translation=str(item.get("translation") or ""),
            )
            for line, item in zip(document.lines, translated_items, strict=False)
        ]
        return SubtitleDocument(lines, language=target_language)

    def _translate_ninerouter_document_fast(
        self,
        items: list[dict[str, Any]],
        document: SubtitleDocument,
        *,
        target_language: str,
        source_language: str,
        on_progress: Any = None,
        on_log: Any = None,
        should_cancel: Any = None,
        wait_if_paused: Any = None,
    ) -> SubtitleDocument:
        if callable(on_log):
            if len(items) <= NINEROUTER_FAST_FULL_DOCUMENT_MAX_LINES:
                on_log(f"[ninerouter] compact STT fast path: 1 request, lines={len(items)}")
            else:
                on_log(
                    "[ninerouter] compact STT chunk path: "
                    f"lines={len(items)}, chunk={NINEROUTER_FAST_CHUNK_LINES}; khong dich tung dong"
                )
        context_pack = (
            "" if len(items) <= NINEROUTER_FAST_FULL_DOCUMENT_MAX_LINES else _build_compact_context_pack(items)
        )
        chunks = (
            [items]
            if len(items) <= NINEROUTER_FAST_FULL_DOCUMENT_MAX_LINES
            else list(chunked(items, NINEROUTER_FAST_CHUNK_LINES))
        )
        translated_by_index: dict[int, dict[str, Any]] = {}
        total = len(chunks)
        for chunk_index, chunk_items in enumerate(chunks, start=1):
            if wait_if_paused:
                wait_if_paused()
            if should_cancel and should_cancel():
                raise RuntimeError("Da dung dich theo yeu cau.")
            translated_chunk = self._post_ninerouter_raw_srt_chunk(
                chunk_items,
                source_language,
                target_language,
                context_pack=context_pack,
            )
            for item in translated_chunk:
                translated_by_index[int(item.get("index") or 0)] = item
            emit_progress(
                on_progress,
                TranslationProgress(
                    engine=self.name,
                    done=min(len(items), chunk_index * NINEROUTER_FAST_CHUNK_LINES),
                    total=len(items),
                    chunk=chunk_index,
                    total_chunks=total,
                    message="raw_srt_chunk",
                ),
            )
        lines = []
        for line in document.lines:
            translated_item = translated_by_index.get(line.index, {})
            lines.append(
                SubtitleLine(
                    line.index,
                    line.start_ms,
                    line.end_ms,
                    line.text,
                    str(translated_item.get("translation") or line.text),
                )
            )
        return SubtitleDocument(lines, language=target_language)

    def bind_runtime_callbacks(self, *, on_log: Any = None) -> None:
        self._runtime_on_log = on_log
        if self._groq_service is not None:
            self._groq_service.bind_runtime_callbacks(on_log=on_log)

    def _runtime_log(self, message: str) -> None:
        callback = self._runtime_on_log
        if callable(callback):
            callback(message)

    def _request_timeout_seconds(
        self,
        items: list[dict[str, Any]],
        *,
        ninerouter_line_repair: bool = False,
    ) -> int:
        line_count = max(1, len(items))
        if self.is_local_ninerouter:
            if ninerouter_line_repair:
                return max(60, self.timeout)
            return max(180, self.timeout)
        if self.is_ninerouter:
            if ninerouter_line_repair:
                return max(20, min(self.timeout, 35))
            if line_count <= 1:
                return max(30, min(self.timeout, 60))
            if line_count <= 4:
                return max(45, min(self.timeout, 90))
            if line_count <= 12:
                return max(60, min(self.timeout, 150))
            if line_count <= 24:
                return max(90, min(self.timeout, 210))
            return max(120, min(self.timeout, 300))
        return self.timeout

    def _attempts_per_model(
        self,
        items: list[dict[str, Any]] | None = None,
        *,
        ninerouter_line_repair: bool = False,
    ) -> int:
        if self.is_ninerouter and (ninerouter_line_repair or len(items or []) <= 1 or len(items or []) > 24):
            return 1
        return 2 if self.is_ninerouter else 3

    def _groq_runtime(self) -> GroqTranslationService:
        if self._groq_service is None:
            runtime_config = load_groq_config(
                api_key=self.api_key,
                base_url=self.base_url,
                model=self.model or GROQ_DEFAULT_MODEL,
                overrides={
                    "translation_mode": self.translation_mode,
                    "batch_size": self.groq_batch_size,
                    "batch_overlap": self.batch_overlap,
                    "min_batch_size": self.min_batch_size,
                    "max_retry_per_batch": self.max_retry_per_batch,
                    "max_concurrency": self.max_concurrency,
                    "use_context_translation": self.use_context_translation,
                    "use_translation_cache": self.use_translation_cache,
                    "auto_model_fallback": self.auto_model_fallback,
                    "auto_repair_batches": self.auto_repair_batches,
                    "request_timeout": self.timeout,
                },
            )
            self._groq_service = GroqTranslationService(runtime_config)
            self._groq_service.bind_runtime_callbacks(on_log=self._runtime_on_log)
        return self._groq_service

    def _update_groq_runtime_metadata(self) -> None:
        if self._groq_service is None:
            return
        self.last_model_used = self._groq_service.last_model_used
        self.last_context_model = self._groq_service.last_context_model
        self.last_provider_name = f"groq:{self.last_model_used or self.model or GROQ_DEFAULT_MODEL}"

    def _post_api_chunk_with_line_repair(
        self,
        items: list[dict[str, Any]],
        source_lang: str,
        target_lang: str,
        *,
        video_context: str = "",
    ) -> list[dict[str, Any]]:
        if self.is_ninerouter and len(items) > 1:
            return self._post_api_chunk(items, source_lang, target_lang, video_context=video_context)
        try:
            return self._post_api_chunk(items, source_lang, target_lang, video_context=video_context)
        except RuntimeError:
            if len(items) <= 1:
                raise
            repaired: list[dict[str, Any]] = []
            for item in items:
                try:
                    repaired.extend(self._post_api_chunk([item], source_lang, target_lang, video_context=video_context))
                except RuntimeError as line_exc:
                    raise RuntimeError(
                        f"Translation API failed to repair subtitle line index={item.get('index')}: {line_exc}"
                    ) from line_exc
            return repaired

    def _post_chat_chunk_with_line_repair(
        self,
        items: list[dict[str, Any]],
        source_lang: str,
        target_lang: str,
        *,
        video_context: str = "",
    ) -> list[dict[str, Any]]:
        return self._post_api_chunk_with_line_repair(
            items,
            source_lang,
            target_lang,
            video_context=video_context,
        )

    def _post_api_chunk(
        self,
        items: list[dict[str, Any]],
        source_lang: str,
        target_lang: str,
        *,
        video_context: str = "",
        ninerouter_line_repair: bool = False,
        preferred_model: str = "",
    ) -> list[dict[str, Any]]:
        if self.wire_api == WIRE_RESPONSES:
            return self._post_responses_chunk(
                items,
                source_lang,
                target_lang,
                video_context=video_context,
                ninerouter_line_repair=ninerouter_line_repair,
                preferred_model=preferred_model,
            )
        return self._post_chat_chunk(
            items,
            source_lang,
            target_lang,
            video_context=video_context,
            ninerouter_line_repair=ninerouter_line_repair,
            preferred_model=preferred_model,
        )

    def _post_chat_chunk(
        self,
        items: list[dict[str, Any]],
        source_lang: str,
        target_lang: str,
        *,
        video_context: str = "",
        ninerouter_line_repair: bool = False,
        preferred_model: str = "",
    ) -> list[dict[str, Any]]:
        prompt = build_subtitle_translation_prompt(
            items,
            source_lang,
            target_lang,
            smooth_vietnamese=self.smooth_vietnamese,
            video_context=video_context,
        )
        system_prompt = (
            "You are a professional subtitle translator and Vietnamese dialogue rewriter "
            "for film/video/TikTok subtitles. First infer the intended meaning from the "
            "whole context, including imperfect ASR/OCR, then write natural target-language "
            "subtitle lines. Do not translate word-by-word. Preserve speaker intent, "
            "pronouns, names, numbers, and facts. Return JSON only."
        )
        models = self._candidate_models(
            source_lang,
            target_lang,
            items,
            video_context,
            ninerouter_line_repair=ninerouter_line_repair,
            preferred_model=preferred_model,
        )
        if self.is_ninerouter and len(items) > 1:
            models = [
                self._select_ninerouter_verified_model(
                    models,
                    items,
                    source_lang,
                    target_lang,
                    video_context=video_context,
                    system_prompt=system_prompt,
                )
            ]
        last_error: Exception | None = None
        for model in models:
            request_timeout = self._request_timeout_seconds(items, ninerouter_line_repair=ninerouter_line_repair)
            max_attempts = self._attempts_per_model(items, ninerouter_line_repair=ninerouter_line_repair)
            for attempt in range(1, max_attempts + 1):
                try:
                    self._runtime_log(
                        f"[api] provider={self.name} model={model} attempt={attempt}/{max_attempts} "
                        f"lines={len(items)} timeout={request_timeout}s wire=chat"
                    )
                    response = requests.post(
                        f"{self.base_url}/chat/completions",
                        headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                        json={
                            "model": model,
                            "messages": [
                                {
                                    "role": "system",
                                    "content": system_prompt,
                                },
                                {"role": "user", "content": prompt},
                            ],
                            "temperature": 0.0,
                            "max_tokens": 8192,
                        },
                        timeout=(10, request_timeout),
                    )
                    if response.status_code >= 400:
                        self._runtime_log(
                            f"[api] provider={self.name} model={model} http={response.status_code} lines={len(items)}"
                        )
                        raise RuntimeError(f"Translation API HTTP {response.status_code}: {response.text[:800]}")
                    try:
                        data = response.json()
                    except ValueError as exc:
                        raise RuntimeError(
                            f"Translation API did not return JSON response: {_safe_api_error(response.text[:500])}"
                        ) from exc
                    content = data.get("choices", [{}])[0].get("message", {}).get("content", "") or ""
                    return _parse_and_validate_segments_response(content, items, target_lang)
                except requests.Timeout:
                    last_error = RuntimeError(
                        f"Translation API timeout sau {request_timeout}s cho {len(items)} dong; thu giam chunk hoac doi provider."
                    )
                    self._runtime_log(
                        f"[api] provider={self.name} model={model} timeout lines={len(items)} attempt={attempt}/{max_attempts}"
                    )
                    if attempt >= max_attempts:
                        break
                    time.sleep(_retry_backoff_seconds(attempt - 1))
                except requests.RequestException as exc:
                    last_error = RuntimeError(f"Translation API network error: {_safe_api_error(str(exc))}")
                    self._runtime_log(
                        f"[api] provider={self.name} model={model} network_error={_safe_api_error(str(exc))}"
                    )
                    if attempt >= max_attempts:
                        break
                    time.sleep(_retry_backoff_seconds(attempt - 1))
                except RuntimeError as exc:
                    last_error = exc
                    if self.is_ninerouter and len(items) > 1:
                        self._clear_ninerouter_verified_model(model)
                    break
        raise RuntimeError(f"Translation API failed after model fallback: {last_error}")

    def _post_responses_chunk(
        self,
        items: list[dict[str, Any]],
        source_lang: str,
        target_lang: str,
        *,
        video_context: str = "",
        ninerouter_line_repair: bool = False,
        preferred_model: str = "",
    ) -> list[dict[str, Any]]:
        prompt = build_subtitle_translation_prompt(
            items,
            source_lang,
            target_lang,
            smooth_vietnamese=self.smooth_vietnamese,
            video_context=video_context,
        )
        system_prompt = (
            "You are a professional subtitle translator and Vietnamese dialogue rewriter for film/video/TikTok subtitles. "
            "First infer the intended meaning from the whole context, including imperfect ASR/OCR, then write natural "
            "target-language subtitle lines. Do not translate word-by-word. Preserve speaker intent, pronouns, names, "
            "numbers, and facts. Return JSON only."
        )
        if self.is_ninerouter and len(items) > 1:
            return self._post_ninerouter_responses_full_document(
                items,
                source_lang,
                target_lang,
                video_context=video_context,
                prompt=prompt,
                system_prompt=system_prompt,
            )
        models = self._candidate_models(
            source_lang,
            target_lang,
            items,
            video_context,
            ninerouter_line_repair=ninerouter_line_repair,
            preferred_model=preferred_model,
        )
        last_error: Exception | None = None
        for model in models:
            request_timeout = self._request_timeout_seconds(items, ninerouter_line_repair=ninerouter_line_repair)
            max_attempts = self._attempts_per_model(items, ninerouter_line_repair=ninerouter_line_repair)
            for attempt in range(1, max_attempts + 1):
                try:
                    self._runtime_log(
                        f"[api] provider={self.name} model={model} attempt={attempt}/{max_attempts} "
                        f"lines={len(items)} timeout={request_timeout}s wire=responses"
                    )
                    response = requests.post(
                        f"{self.base_url}/responses",
                        headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                        json={
                            "model": model,
                            "instructions": system_prompt,
                            "input": prompt,
                            "temperature": 0.0,
                            "max_output_tokens": 8192,
                        },
                        timeout=(10, request_timeout),
                    )
                    if response.status_code >= 400:
                        self._runtime_log(
                            f"[api] provider={self.name} model={model} http={response.status_code} lines={len(items)}"
                        )
                        raise RuntimeError(f"Translation API HTTP {response.status_code}: {response.text[:800]}")
                    try:
                        data = response.json()
                    except ValueError as exc:
                        raise RuntimeError(
                            f"Translation API did not return JSON response: {_safe_api_error(response.text[:500])}"
                        ) from exc
                    content = _extract_responses_text(data)
                    translated = _parse_and_validate_segments_response(content, items, target_lang)
                    self.last_model_used = model
                    self.last_provider_name = f"{self.name}:{model}"
                    return translated
                except requests.Timeout:
                    last_error = RuntimeError(
                        f"Translation API timeout sau {request_timeout}s cho {len(items)} dong; thu giam chunk hoac doi provider."
                    )
                    self._runtime_log(
                        f"[api] provider={self.name} model={model} timeout lines={len(items)} attempt={attempt}/{max_attempts}"
                    )
                    if attempt >= max_attempts:
                        break
                    time.sleep(_retry_backoff_seconds(attempt - 1))
                except requests.RequestException as exc:
                    last_error = RuntimeError(f"Translation API network error: {_safe_api_error(str(exc))}")
                    self._runtime_log(
                        f"[api] provider={self.name} model={model} network_error={_safe_api_error(str(exc))}"
                    )
                    if attempt >= max_attempts:
                        break
                    time.sleep(_retry_backoff_seconds(attempt - 1))
                except RuntimeError as exc:
                    last_error = exc
                    if self.is_ninerouter and len(items) > 1:
                        self._clear_ninerouter_verified_model(model)
                    break
        raise RuntimeError(f"Translation API failed after model fallback: {last_error}")

    def _post_ninerouter_responses_full_document(
        self,
        items: list[dict[str, Any]],
        source_lang: str,
        target_lang: str,
        *,
        video_context: str,
        prompt: str,
        system_prompt: str,
    ) -> list[dict[str, Any]]:
        models = self._candidate_models(source_lang, target_lang, items, video_context)
        last_error: Exception | None = None
        for model in models:
            try:
                self._select_ninerouter_verified_model(
                    [model],
                    items,
                    source_lang,
                    target_lang,
                    video_context=video_context,
                    system_prompt=system_prompt,
                )
            except Exception as exc:
                last_error = exc
                continue

            request_timeout = self._request_timeout_seconds(items)
            self._runtime_log(f"[ninerouter] full_document model={model} lines={len(items)} timeout={request_timeout}s")
            try:
                response = requests.post(
                    f"{self.base_url}/responses",
                    headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                    json={
                        "model": model,
                        "instructions": system_prompt,
                        "input": prompt,
                        "temperature": 0.0,
                        "max_output_tokens": 8192,
                    },
                    timeout=(10, request_timeout),
                )
                if response.status_code >= 400:
                    raise RuntimeError(f"Translation API HTTP {response.status_code}: {response.text[:800]}")
                data = response.json()
                content = _extract_responses_text(data)
                translated = _parse_and_validate_segments_response(content, items, target_lang)
                self.last_model_used = model
                self.last_provider_name = f"{self.name}:{model}"
                return translated
            except requests.Timeout:
                last_error = RuntimeError(
                    f"Translation API timeout sau {request_timeout}s cho {len(items)} dong; thu model NineRouter khac."
                )
                self._runtime_log(f"[ninerouter] full_timeout model={model}; thu model tiep theo")
            except requests.RequestException as exc:
                last_error = RuntimeError(f"Translation API network error: {_safe_api_error(str(exc))}")
                self._runtime_log(f"[ninerouter] full_network_error model={model} error={_safe_api_error(str(exc))}")
            except RuntimeError as exc:
                last_error = exc
                self._runtime_log(
                    f"[ninerouter] full_failed model={model} error={_safe_api_error(str(exc))}; thu model tiep theo"
                )
            self._clear_ninerouter_verified_model(model)
        raise RuntimeError(f"Translation API failed after model fallback: {last_error}")

    def _post_ninerouter_raw_srt_chunk(
        self,
        items: list[dict[str, Any]],
        source_lang: str,
        target_lang: str,
        *,
        context_pack: str = "",
        allow_repair: bool = True,
        only_model: str = "",
    ) -> list[dict[str, Any]]:
        models = [only_model] if only_model else self._candidate_ninerouter_compact_models()
        prompt = _build_compact_transcript_translation_prompt(
            items,
            source_lang,
            target_lang,
            context_pack=context_pack,
        )
        system_prompt = (
            "You are a film subtitle editor. Translate numbered transcript lines as one dialogue passage. "
            "For Vietnamese targets, return JSON only with the required id/full_vi/anchors_preserved/dropped/needs_review/reason fields. "
            "For other targets, return exactly one output row per input row."
        )
        last_error: Exception | None = None
        gateway_error_count = 0
        for model in models:
            timeout_seconds = self._raw_srt_timeout_seconds(items)
            self._runtime_log(f"[ninerouter] compact_stt model={model} lines={len(items)} timeout={timeout_seconds}s")
            try:
                response = requests.post(
                    f"{self.base_url}/responses",
                    headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                    json={
                        "model": model,
                        "instructions": system_prompt,
                        "input": prompt,
                        "temperature": 0.0,
                        "max_output_tokens": _raw_srt_max_output_tokens(items),
                    },
                    timeout=(10, timeout_seconds),
                )
                if response.status_code >= 400:
                    raise RuntimeError(f"Translation API HTTP {response.status_code}: {response.text[:800]}")
                content = _extract_responses_text(response.json())
                translated = _parse_compact_transcript_response(
                    content,
                    items,
                    target_lang,
                    strict_quality=not allow_repair,
                )
                bad_indices = _unusable_translation_indices(translated, target_lang)
                if bad_indices:
                    if allow_repair and len(items) > 1 and len(bad_indices) <= max(12, len(items) // 2):
                        self._runtime_log(
                            f"[ninerouter] compact_stt repair {len(bad_indices)} dong con sot ngon ngu dich trong 1 request"
                        )
                        source_by_index = {
                            _item_index(item, fallback): item for fallback, item in enumerate(items, start=1)
                        }
                        repair_items = [source_by_index[index] for index in bad_indices if index in source_by_index]
                        try:
                            repaired = self._post_ninerouter_raw_srt_chunk(
                                repair_items,
                                source_lang,
                                target_lang,
                                context_pack=context_pack,
                                allow_repair=False,
                                only_model=model,
                            )
                            repaired_by_index = {
                                _item_index(item, fallback): item for fallback, item in enumerate(repaired, start=1)
                            }
                            translated = [
                                repaired_by_index.get(_item_index(item, fallback), item)
                                for fallback, item in enumerate(translated, start=1)
                            ]
                        except Exception as repair_exc:
                            self._runtime_log(
                                f"[ninerouter] compact_stt repair_failed error={_safe_api_error(str(repair_exc))}; giu ket qua block"
                            )
                            try:
                                repaired = self._repair_ninerouter_bad_lines_individually(
                                    repair_items,
                                    source_lang,
                                    target_lang,
                                    video_context=_build_video_context_from_items(items),
                                    preferred_model=model,
                                )
                                repaired_by_index = {
                                    _item_index(item, fallback): item for fallback, item in enumerate(repaired, start=1)
                                }
                                translated = [
                                    repaired_by_index.get(_item_index(item, fallback), item)
                                    for fallback, item in enumerate(translated, start=1)
                                ]
                            except Exception as line_exc:
                                self._runtime_log(
                                    "[ninerouter] compact_stt line_repair_failed "
                                    f"error={_safe_api_error(str(line_exc))}; giu ket qua block"
                                )
                    elif not allow_repair or len(bad_indices) > max(12, len(items) // 2):
                        raise RuntimeError(f"raw SRT output invalid: unusable={bad_indices[:10]}")
                self.last_model_used = model
                self.last_provider_name = f"{self.name}:{model}"
                return translated
            except requests.Timeout:
                last_error = RuntimeError(f"raw SRT timeout sau {timeout_seconds}s")
                self._runtime_log(f"[ninerouter] compact_stt_timeout model={model}; thu model tiep theo")
            except requests.RequestException as exc:
                last_error = RuntimeError(f"raw SRT network error: {_safe_api_error(str(exc))}")
                self._runtime_log(
                    f"[ninerouter] compact_stt_network_error model={model} error={_safe_api_error(str(exc))}"
                )
            except Exception as exc:
                last_error = exc
                self._runtime_log(f"[ninerouter] compact_stt_failed model={model} error={_safe_api_error(str(exc))}")
                if _is_ninerouter_gateway_error(exc):
                    gateway_error_count += 1
                    if gateway_error_count >= 2:
                        self._runtime_log(
                            "[ninerouter] gateway loi lien tiep, dung model fallback som de chuyen provider."
                        )
                        break
            self._clear_ninerouter_verified_model(model)
        raise RuntimeError(f"NineRouter raw SRT failed after model fallback: {last_error}")

    def _repair_ninerouter_bad_lines_individually(
        self,
        items: list[dict[str, Any]],
        source_lang: str,
        target_lang: str,
        *,
        video_context: str = "",
        preferred_model: str = "",
    ) -> list[dict[str, Any]]:
        repaired: list[dict[str, Any]] = []
        for item in items:
            repaired.extend(
                self._post_api_chunk(
                    [item],
                    source_lang,
                    target_lang,
                    video_context=video_context,
                    ninerouter_line_repair=True,
                    preferred_model=preferred_model,
                )
            )
        return repaired

    def _probe_ninerouter_raw_srt_model(
        self,
        model: str,
        items: list[dict[str, Any]],
        source_lang: str,
        target_lang: str,
        *,
        context_pack: str = "",
    ) -> None:
        if self._ninerouter_verified_model == model:
            self._runtime_log(f"[ninerouter] probe_cache_hit model={model}")
            return
        probe_items = _ninerouter_probe_items(items)
        prompt = _build_compact_transcript_translation_prompt(probe_items, source_lang, target_lang, context_pack="")
        probe_timeout = max(120, self.timeout) if self.is_local_ninerouter else 30
        self._runtime_log(
            f"[ninerouter] probe compact_stt model={model} lines={len(probe_items)} timeout={probe_timeout}s"
        )
        response = requests.post(
            f"{self.base_url}/responses",
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "instructions": (
                    "You are a film subtitle editor. "
                    "For Vietnamese targets, return JSON only with id/full_vi/anchors_preserved/dropped/needs_review/reason."
                ),
                "input": prompt,
                "temperature": 0.0,
                "max_output_tokens": 1024,
            },
            timeout=(10, probe_timeout),
        )
        if response.status_code >= 400:
            raise RuntimeError(f"probe HTTP {response.status_code}: {response.text[:500]}")
        content = _extract_responses_text(response.json())
        _parse_compact_transcript_response(content, probe_items, target_lang)
        self._ninerouter_verified_model = model
        self.last_model_used = model
        self.last_provider_name = f"{self.name}:{model}"
        self._runtime_log(f"[ninerouter] probe_ok model={model}; dung model nay cho compact STT")

    def _raw_srt_timeout_seconds(self, items: list[dict[str, Any]]) -> int:
        line_count = max(1, len(items))
        if self.is_local_ninerouter:
            # Local 9router (e.g. cx/gpt-5.5 with high reasoning) can be slow; do not cap low.
            if line_count <= 30:
                return max(120, self.timeout)
            if line_count <= 90:
                return max(240, self.timeout)
            return max(360, self.timeout)
        if line_count <= 30:
            return max(10, min(self.timeout, 35))
        if line_count <= 90:
            return max(30, min(self.timeout, 90))
        return max(60, min(self.timeout, 180))

    def _select_ninerouter_verified_model(
        self,
        models: list[str],
        items: list[dict[str, Any]],
        source_lang: str,
        target_lang: str,
        *,
        video_context: str,
        system_prompt: str,
    ) -> str:
        if self._ninerouter_verified_model and self._ninerouter_verified_model in models:
            self._runtime_log(f"[ninerouter] probe_cache_hit model={self._ninerouter_verified_model}")
            return self._ninerouter_verified_model
        probe_items = _ninerouter_probe_items(items)
        probe_prompt = build_subtitle_translation_prompt(
            probe_items,
            source_lang,
            target_lang,
            smooth_vietnamese=self.smooth_vietnamese,
            video_context=video_context,
        )
        if self.is_local_ninerouter:
            # Local 9router (cx/gpt-5.5 with high/xhigh reasoning) can be slow on cold start;
            # do not cap the probe low or it spuriously fails even though the model works.
            probe_timeout = max(120, int(self.timeout or 120))
        else:
            probe_timeout = max(20, min(45, int(self.timeout or 30)))
        last_error: Exception | None = None
        for model in models:
            try:
                self._runtime_log(f"[ninerouter] probe model={model} lines={len(probe_items)} timeout={probe_timeout}s")
                response = requests.post(
                    f"{self.base_url}/responses",
                    headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                    json={
                        "model": model,
                        "instructions": system_prompt,
                        "input": probe_prompt,
                        "temperature": 0.0,
                        "max_output_tokens": 1024,
                    },
                    timeout=(10, probe_timeout),
                )
                if response.status_code >= 400:
                    raise RuntimeError(f"Translation API HTTP {response.status_code}: {response.text[:500]}")
                data = response.json()
                content = _extract_responses_text(data)
                _parse_and_validate_segments_response(content, probe_items, target_lang)
                self._ninerouter_verified_model = model
                self.last_model_used = model
                self.last_provider_name = f"{self.name}:{model}"
                self._runtime_log(f"[ninerouter] probe_ok model={model}; dung model nay cho full SRT")
                return model
            except requests.Timeout:
                last_error = RuntimeError(f"probe timeout sau {probe_timeout}s")
                self._runtime_log(f"[ninerouter] probe_timeout model={model}")
            except requests.RequestException as exc:
                last_error = RuntimeError(f"probe network error: {_safe_api_error(str(exc))}")
                self._runtime_log(f"[ninerouter] probe_network_error model={model} error={_safe_api_error(str(exc))}")
            except Exception as exc:
                last_error = exc
                self._runtime_log(f"[ninerouter] probe_failed model={model} error={_safe_api_error(str(exc))}")
        raise RuntimeError(f"NineRouter khong co model nao dich thu thanh cong: {last_error}")

    def _clear_ninerouter_verified_model(self, model: str) -> None:
        if self._ninerouter_verified_model == model:
            self._ninerouter_verified_model = ""

    def _candidate_models(
        self,
        source_lang: str,
        target_lang: str,
        items: list[dict[str, Any]],
        video_context: str,
        *,
        ninerouter_line_repair: bool = False,
        preferred_model: str = "",
    ) -> list[str]:
        configured = (self.model or "").strip()
        if self.is_ninerouter:
            if ninerouter_line_repair:
                return self._candidate_ninerouter_line_repair_models(configured, preferred_model=preferred_model)
            return self._candidate_ninerouter_models(configured)
        if not self.is_groq:
            return [configured]
        sample = " ".join(
            [
                str(source_lang or ""),
                str(video_context or ""),
                " ".join(str(item.get("text") or "") for item in items),
            ]
        )
        target_is_vi = normalize_language_code(target_lang) == "vi"
        source_is_zh = normalize_language_code(source_lang).startswith("zh") or (
            normalize_language_code(source_lang) in {"", "auto"}
            and (contains_cjk(sample) or looks_romanized_cjk_text(sample))
        )
        models = list(GROQ_TRANSLATION_MODELS if target_is_vi and source_is_zh else GROQ_NON_ZH_PREFERRED_MODELS)
        if configured and configured not in models:
            models.insert(0, configured)
        elif configured and not (target_is_vi and source_is_zh) and configured != GROQ_DEFAULT_MODEL:
            models = [configured, *[model for model in models if model != configured]]
        return list(dict.fromkeys(model for model in models if model))

    def _candidate_ninerouter_models(self, configured: str) -> list[str]:
        configured_name = self._configured_model_name(configured)
        if self.is_local_ninerouter:
            return [configured_name or NINEROUTER_LOCAL_DEFAULT_MODEL]
        models = list(NINEROUTER_MODEL_CANDIDATES)
        if configured_name:
            models = [configured_name, *[model for model in models if model != configured_name]]
        return list(dict.fromkeys(model for model in models if model))

    def _candidate_ninerouter_line_repair_models(self, configured: str, *, preferred_model: str = "") -> list[str]:
        preferred_name = self._configured_model_name(preferred_model)
        if preferred_name:
            return [preferred_name]
        configured_name = self._configured_model_name(configured)
        if self.is_local_ninerouter:
            return [configured_name or NINEROUTER_LOCAL_DEFAULT_MODEL]
        models = []
        if configured_name in NINEROUTER_MODEL_CANDIDATES:
            models.append(configured_name)
        models.extend(NINEROUTER_MODEL_CANDIDATES)
        return list(dict.fromkeys(model for model in models if model))[:2]

    def _candidate_ninerouter_compact_models(self) -> list[str]:
        configured_name = self._configured_model_name()
        if self.is_local_ninerouter:
            return [configured_name or NINEROUTER_LOCAL_DEFAULT_MODEL]
        if configured_name:
            models = [configured_name, NINEROUTER_DEFAULT_MODEL]
        else:
            models = list(NINEROUTER_COMPACT_STT_FAST_MODELS)
        return list(dict.fromkeys(model for model in models if model))[:2]

    def _configured_model_name(self, value: str | None = None) -> str:
        configured = (value if value is not None else self.model or "").strip()
        if configured.casefold() in {"", "auto", "ninerouter_auto"}:
            return ""
        return configured

    def _display_model_name(self) -> str:
        configured = self._configured_model_name()
        if self.is_local_ninerouter and not configured:
            return NINEROUTER_LOCAL_DEFAULT_MODEL
        if self.is_ninerouter and not configured:
            return f"{NINEROUTER_AUTO_MODEL} ({NINEROUTER_MODEL_CANDIDATES[0]})"
        return configured or self.model

    def _cache_namespace(self, video_context: str) -> str:
        context_digest = hashlib.sha1(str(video_context or "").encode("utf-8")).hexdigest()[:12]
        return f"{self.name}:{self.base_url}:{self.model}:{self.prompt_version}:ctx={context_digest}"


def _is_ninerouter_gateway_error(error: BaseException) -> bool:
    text = str(error or "").casefold()
    return any(marker in text for marker in ("http 502", "http 503", "http 504", "bad gateway", "gateway timeout"))


def _build_raw_srt_translation_prompt(
    items: list[dict[str, Any]],
    source_lang: str,
    target_lang: str,
    *,
    context_pack: str = "",
) -> str:
    mode_label = _first_non_empty_item_value(items, ("rewrite_mode", "translation_mode", "mode"))
    length_policy = _first_non_empty_item_value(items, ("length_policy", "subtitle_length_policy"))
    target_code = normalize_language_code(target_lang)
    rules = [
        "Read the entire SRT/chunk as one dialogue passage before translating.",
        "Do not translate word-by-word; write natural spoken subtitle lines.",
        "Keep every subtitle index and timecode exactly as provided.",
        "Do not merge, remove, split, reorder, or duplicate subtitle blocks.",
        "Preserve names, numbers, facts, speaker intent, and who does what to whom.",
        "Return SRT only. No markdown, no notes, no JSON.",
    ]
    if target_code == "vi":
        rules.extend(
            [
                "Output natural Vietnamese in Latin script.",
                "Avoid stiff machine translation and random Sino-Vietnamese literal names.",
                HARD_SUBTITLE_LOCALIZATION_GUIDANCE,
                "Keep each line concise enough for subtitle/TTS, but do not drop the core meaning.",
                "Preserve semantic anchors: who, does what, to whom/what, named entities, numbers, time, negation, question, command, and punchline.",
                "Do not drop action/object just to make the line shorter.",
                "Example: 'hold my poodle' must still keep the hold+object meaning; 'Santa's coming' must still keep Santa/Noel arriving.",
                "If the source is Mandarin pinyin or imperfect ASR, infer conservatively from context.",
            ]
        )
    context_block = ""
    if str(context_pack or "").strip():
        context_block = (
            "\nContext notes for consistency only; do not translate this block directly:\n"
            + str(context_pack).strip()
            + "\n"
        )
    return (
        "Translate this SRT.\n"
        f"Source language: {source_lang or 'auto'}\n"
        f"Target language: {target_lang}\n"
        + (f"Mode: {mode_label}\n" if mode_label else "")
        + (f"Length policy: {length_policy}\n" if length_policy else "")
        + "\n".join(f"- {rule}" for rule in rules)
        + context_block
        + "\nSRT:\n"
        + _items_to_raw_srt(items)
    )


def _build_compact_transcript_translation_prompt(
    items: list[dict[str, Any]],
    source_lang: str,
    target_lang: str,
    *,
    context_pack: str = "",
) -> str:
    mode_label = _first_non_empty_item_value(items, ("rewrite_mode", "translation_mode", "mode"))
    length_policy = _first_non_empty_item_value(items, ("length_policy", "subtitle_length_policy"))
    target_code = normalize_language_code(target_lang)
    rules = [
        "Read all numbered lines as one continuous dialogue context.",
        "Do not translate word-by-word; write natural spoken subtitle lines.",
        "Keep every index unchanged. Do not add markdown, notes, timecodes, or extra rows.",
        "Preserve names, numbers, facts, speaker intent, and who does what to whom.",
    ]
    if target_code == "vi":
        rules.extend(
            [
                "Return JSON only.",
                'Output JSON as an array or {"segments": [...]} where each item is '
                '{"id":"<same as input index>","full_vi":"...","anchors_preserved":[...],'
                '"dropped":[...],"needs_review":false,"reason":"..."}.',
                "Output natural Vietnamese in Latin script.",
                "Do not leave Chinese/Japanese/Korean characters in the translation.",
                HARD_SUBTITLE_LOCALIZATION_GUIDANCE,
                "Keep each line concise enough for subtitle/TTS, but do not drop the core meaning.",
                "Preserve semantic anchors: who, does what, to whom/what, named entities, numbers, time, negation, question, command, and punchline.",
                "Do not drop action/object just to make the line shorter.",
                "Example: 'hold my poodle' must still keep the hold+object meaning; 'Santa's coming' must still keep Santa/Noel arriving.",
                "Example: 'I need to speak to Liz' must still keep needing to speak/meet Liz.",
                "Only drop filler like yo, okay, uh, ah, or meaningless repetition.",
                "If the source is Mandarin pinyin or imperfect ASR, infer conservatively from context.",
            ]
        )
    else:
        rules.append("Return exactly one output row per input row using: index<TAB>translation.")
    context_block = ""
    if str(context_pack or "").strip():
        context_block = (
            "\nContext notes for consistency only; do not translate this block directly:\n"
            + str(context_pack).strip()
            + "\n"
        )
    return (
        "Translate these numbered transcript lines.\n"
        f"Source language: {source_lang or 'auto'}\n"
        f"Target language: {target_lang}\n"
        + (f"Mode: {mode_label}\n" if mode_label else "")
        + (f"Length policy: {length_policy}\n" if length_policy else "")
        + "\n".join(f"- {rule}" for rule in rules)
        + context_block
        + "\nLines:\n"
        + _items_to_compact_transcript(items)
    )


def _items_to_compact_transcript(items: list[dict[str, Any]]) -> str:
    rows: list[str] = []
    for fallback_index, item in enumerate(items, start=1):
        index = _item_index(item, fallback_index)
        text = clean_subtitle_text(str(item.get("text") or "")).replace("\t", " ").replace("\n", " ").strip()
        rows.append(f"{index}\t{text or ' '}")
    return "\n".join(rows).strip()


def _first_non_empty_item_value(items: list[dict[str, Any]], keys: tuple[str, ...]) -> str:
    for item in items:
        if not isinstance(item, dict):
            continue
        for key in keys:
            value = str(item.get(key) or "").strip()
            if value:
                return value
    return ""


def _items_to_raw_srt(items: list[dict[str, Any]]) -> str:
    blocks: list[str] = []
    for fallback_index, item in enumerate(items, start=1):
        index = _item_index(item, fallback_index)
        start_ms = _item_ms(item, "start_ms", (fallback_index - 1) * 1000)
        end_ms = _item_ms(item, "end_ms", start_ms + 900)
        if end_ms <= start_ms:
            end_ms = start_ms + 500
        text = clean_subtitle_text(str(item.get("text") or "")).strip() or " "
        blocks.append(
            "\n".join(
                [
                    str(index),
                    f"{ms_to_srt_time(start_ms)} --> {ms_to_srt_time(end_ms)}",
                    text,
                ]
            )
        )
    return "\n\n".join(blocks).strip()


def _item_index(item: dict[str, Any], fallback: int) -> int:
    try:
        return int(item.get("index", fallback))
    except (TypeError, ValueError):
        return fallback


def _item_ms(item: dict[str, Any], key: str, fallback: int) -> int:
    try:
        return int(item.get(key, fallback))
    except (TypeError, ValueError):
        return fallback


def _raw_srt_max_output_tokens(items: list[dict[str, Any]]) -> int:
    source_chars = sum(len(str(item.get("text") or "")) for item in items)
    estimate = source_chars * 4 + len(items) * 80
    return max(2048, min(16000, estimate))


def _build_compact_context_pack(items: list[dict[str, Any]], *, max_chars: int = 1800) -> str:
    if not items:
        return ""
    anchors: list[str] = [
        "This is one continuous video transcript. Keep names, pronouns, terms, and tone consistent across chunks."
    ]
    sample_items = items[:8]
    sample_items = [*items[:8], *items[-8:]] if len(items) > 16 else items
    for item in sample_items:
        text = " ".join(str(item.get("text") or "").split())
        if not text:
            continue
        anchors.append(f"{_item_index(item, len(anchors))}. {text}")
        if sum(len(line) + 1 for line in anchors) >= max_chars:
            break
    return "\n".join(anchors)[:max_chars]


def _parse_translated_srt_response(
    content: str,
    items: list[dict[str, Any]],
    target_lang: str,
    *,
    strict_quality: bool = True,
) -> list[dict[str, Any]]:
    parsed = _parse_srt_blocks_with_indices(content)
    expected_indices = [_item_index(item, fallback) for fallback, item in enumerate(items, start=1)]
    if len(parsed) != len(items):
        raise RuntimeError(f"raw SRT output invalid: expected {len(items)} blocks, got {len(parsed)}")

    parsed_indices = [index for index, _start_ms, _end_ms, _text in parsed]
    source_by_index = {_item_index(item, fallback): item for fallback, item in enumerate(items, start=1)}
    translations: dict[int, str] = {}
    duplicates: set[int] = set()
    unexpected: list[int] = []

    use_declared_indices = set(parsed_indices) == set(expected_indices)
    for position, (declared_index, _start_ms, _end_ms, text) in enumerate(parsed):
        index = declared_index if use_declared_indices else expected_indices[position]
        if index not in source_by_index:
            unexpected.append(index)
            continue
        if index in translations:
            duplicates.add(index)
        translations[index] = clean_subtitle_text(text)

    missing = [index for index in expected_indices if index not in translations]
    empty = [index for index in expected_indices if index in translations and not translations[index].strip()]
    unusable = (
        _unusable_translation_indices(
            [{**source_by_index[index], "translation": translations.get(index, "")} for index in expected_indices],
            target_lang,
        )
        if strict_quality
        else []
    )
    errors: list[str] = []
    if missing:
        errors.append(f"missing={missing[:10]}")
    if duplicates:
        errors.append(f"duplicate={sorted(duplicates)[:10]}")
    if unexpected:
        errors.append(f"unexpected={unexpected[:10]}")
    if empty:
        errors.append(f"empty={empty[:10]}")
    if unusable:
        errors.append(f"unusable={unusable[:10]}")
    if errors:
        raise RuntimeError("raw SRT output invalid: " + "; ".join(errors))
    repeated = _suspicious_repeated_translation_indices(
        translations,
        [source_by_index[index] for index in expected_indices if index in source_by_index],
    )
    if repeated:
        raise RuntimeError(f"raw SRT output invalid: repeated={repeated[:10]}")

    target_code = normalize_language_code(target_lang)
    output: list[dict[str, Any]] = []
    for index in expected_indices:
        item = source_by_index[index]
        translation = translations[index].strip()
        if target_code == "vi":
            translation = _clean_vietnamese_spacing(translation)
        output.append({**item, "translation": translation})
    return output


def _parse_compact_transcript_response(
    content: str,
    items: list[dict[str, Any]],
    target_lang: str,
    *,
    strict_quality: bool = True,
) -> list[dict[str, Any]]:
    json_error: RuntimeError | None = None
    try:
        return _parse_and_validate_segments_response(
            content,
            items,
            target_lang,
            strict_quality=strict_quality,
        )
    except RuntimeError as exc:
        json_error = exc
    parsed_rows = _parse_compact_transcript_rows(content)
    if not parsed_rows:
        cleaned = _strip_srt_response_fence(content)
        if "-->" not in cleaned and not re.search(r"(?m)^\s*\d+\s*(?:\t|\|| - |[.]\s+)", cleaned):
            raise json_error or RuntimeError("compact transcript output invalid")
        return _parse_translated_srt_response(
            content,
            items,
            target_lang,
            strict_quality=strict_quality,
        )
    expected_indices = [_item_index(item, fallback) for fallback, item in enumerate(items, start=1)]
    if len(parsed_rows) != len(items):
        raise RuntimeError(f"compact transcript output invalid: expected {len(items)} rows, got {len(parsed_rows)}")

    parsed_indices = [index for index, _text in parsed_rows]
    source_by_index = {_item_index(item, fallback): item for fallback, item in enumerate(items, start=1)}
    translations: dict[int, str] = {}
    duplicates: set[int] = set()
    unexpected: list[int] = []
    use_declared_indices = set(parsed_indices) == set(expected_indices)
    for position, (declared_index, text) in enumerate(parsed_rows):
        index = declared_index if use_declared_indices else expected_indices[position]
        if index not in source_by_index:
            unexpected.append(index)
            continue
        if index in translations:
            duplicates.add(index)
        translations[index] = clean_subtitle_text(text)

    missing = [index for index in expected_indices if index not in translations]
    empty = [index for index in expected_indices if index in translations and not translations[index].strip()]
    unusable = (
        _unusable_translation_indices(
            [{**source_by_index[index], "translation": translations.get(index, "")} for index in expected_indices],
            target_lang,
        )
        if strict_quality
        else []
    )
    errors: list[str] = []
    if missing:
        errors.append(f"missing={missing[:10]}")
    if duplicates:
        errors.append(f"duplicate={sorted(duplicates)[:10]}")
    if unexpected:
        errors.append(f"unexpected={unexpected[:10]}")
    if empty:
        errors.append(f"empty={empty[:10]}")
    if unusable:
        errors.append(f"unusable={unusable[:10]}")
    if errors:
        raise RuntimeError("compact transcript output invalid: " + "; ".join(errors))
    repeated = _suspicious_repeated_translation_indices(translations, source_by_index)
    if repeated:
        raise RuntimeError(f"compact transcript output invalid: repeated={repeated[:10]}")

    target_code = normalize_language_code(target_lang)
    output: list[dict[str, Any]] = []
    for index in expected_indices:
        item = source_by_index[index]
        translation = translations[index].strip()
        if target_code == "vi":
            translation = _clean_vietnamese_spacing(translation)
        output.append({**item, "translation": translation})
    return output


def _parse_compact_transcript_rows(content: str) -> list[tuple[int, str]]:
    cleaned = _strip_srt_response_fence(content)
    rows: list[tuple[int, str]] = []
    for raw_line in cleaned.replace("\r\n", "\n").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = re.match(r"^(\d+)\s*(?:\t|\|| - |[.]\s+)\s*(.+)$", line)
        if not match:
            continue
        rows.append((int(match.group(1)), clean_subtitle_text(match.group(2))))
    return rows


def _unusable_translation_indices(items: list[dict[str, Any]], target_lang: str) -> list[int]:
    bad: list[int] = []
    for fallback, item in enumerate(items, start=1):
        translation = str(item.get("translation") or "").strip()
        if not translation:
            continue
        if not _is_usable_provider_translation(str(item.get("text") or ""), translation, target_lang):
            bad.append(_item_index(item, fallback))
    return bad


def _parse_srt_blocks_with_indices(content: str) -> list[tuple[int, int, int, str]]:
    cleaned = _strip_srt_response_fence(content)
    start_match = re.search(
        r"(?m)^\s*\d+\s*\n\s*\d{1,3}:\d{1,2}:\d{1,2}[,.]\d{1,3}\s*-->",
        cleaned,
    )
    if start_match:
        cleaned = cleaned[start_match.start() :]
    blocks = re.split(r"\n\s*\n", cleaned.replace("\r\n", "\n").strip())
    parsed: list[tuple[int, int, int, str]] = []
    for block in blocks:
        raw_lines = [line.strip() for line in block.splitlines() if line.strip()]
        if len(raw_lines) < 2:
            continue
        declared_index: int
        if raw_lines[0].isdigit() and "-->" in raw_lines[1]:
            declared_index = int(raw_lines[0])
            time_line = raw_lines[1]
            body = raw_lines[2:]
        elif "-->" in raw_lines[0]:
            declared_index = len(parsed) + 1
            time_line = raw_lines[0]
            body = raw_lines[1:]
        else:
            continue
        start_text, end_text = [part.strip().split(" ")[0] for part in time_line.split("-->", 1)]
        try:
            start_ms = srt_time_to_ms(start_text)
            end_ms = srt_time_to_ms(end_text)
        except ValueError:
            continue
        text = clean_subtitle_text("\n".join(body))
        parsed.append((declared_index, start_ms, end_ms, text))
    return parsed


def _strip_srt_response_fence(content: str) -> str:
    cleaned = str(content or "").strip().replace("\ufeff", "")
    fence = re.match(r"^```(?:srt|subrip|text)?\s*(.*?)\s*```$", cleaned, re.DOTALL | re.IGNORECASE)
    if fence:
        return fence.group(1).strip()
    return cleaned


def _parse_and_validate_segments_response(
    content: str,
    items: list[dict[str, Any]],
    target_lang: str,
    *,
    strict_quality: bool = True,
) -> list[dict[str, Any]]:
    try:
        data = json.loads(strip_json_fence(content))
    except Exception as exc:
        raise RuntimeError(f"Translation API did not return valid JSON: {exc}") from exc
    entries = extract_structured_translation_entries(data)
    if not entries:
        raise RuntimeError("Translation API JSON missing segments array")

    expected_indices: list[int] = []
    source_by_index: dict[int, dict[str, Any]] = {}
    for fallback_index, item in enumerate(items, start=1):
        try:
            index = int(item.get("index", fallback_index))
        except (TypeError, ValueError):
            index = fallback_index
        expected_indices.append(index)
        source_by_index[index] = item

    translations: dict[int, dict[str, Any]] = {}
    duplicates: set[int] = set()
    unexpected: list[int] = []
    for entry in entries:
        index = int(entry["index"])
        if index not in source_by_index:
            unexpected.append(index)
            continue
        if index in translations:
            duplicates.add(index)
        translations[index] = entry

    missing = [index for index in expected_indices if index not in translations]
    empty = [
        index
        for index in expected_indices
        if index in translations and not str(translations[index].get("translation") or "").strip()
    ]
    unusable = [
        index
        for index in expected_indices
        if index in translations
        and str(translations[index].get("translation") or "").strip()
        and not _is_usable_provider_translation(
            str(source_by_index[index].get("text") or ""),
            str(translations[index].get("translation") or ""),
            target_lang,
        )
    ]
    errors: list[str] = []
    if missing:
        errors.append(f"missing={missing[:10]}")
    if duplicates:
        errors.append(f"duplicate={sorted(duplicates)[:10]}")
    if unexpected:
        errors.append(f"unexpected={unexpected[:10]}")
    if empty:
        errors.append(f"empty={empty[:10]}")
    if strict_quality and unusable:
        errors.append(f"unusable={unusable[:10]}")
    if errors:
        raise RuntimeError("Translation API output invalid: " + "; ".join(errors))
    repeated = _suspicious_repeated_translation_indices(translations, source_by_index)
    if repeated:
        raise RuntimeError(f"Translation API output invalid: repeated={repeated[:10]}")

    target_code = normalize_language_code(target_lang)
    output: list[dict[str, Any]] = []
    for index in expected_indices:
        item = source_by_index[index]
        entry = translations[index]
        translation = str(entry.get("translation") or "").strip()
        if target_code == "vi":
            translation = _clean_vietnamese_spacing(translation)
        output.append(
            {
                **item,
                "translation": translation,
                "full_vi": str(entry.get("full_vi") or translation).strip(),
                "anchors_preserved": list(entry.get("anchors_preserved") or []),
                "dropped": list(entry.get("dropped") or []),
                "needs_review": bool(entry.get("needs_review", False)),
                "reason": str(entry.get("reason") or "").strip(),
            }
        )
    return output


def _clean_vietnamese_spacing(text: str) -> str:
    value = " ".join(str(text or "").split())
    value = value.replace(" ,", ",").replace(" .", ".").replace(" !", "!").replace(" ?", "?")
    return value


def _safe_api_error(text: str) -> str:
    value = str(text or "")
    value = re.sub(r"Bearer\s+[A-Za-z0-9._~+/=-]+", "Bearer ***", value, flags=re.IGNORECASE)
    value = re.sub(r"(api[_-]?key|token|secret)=([^\s&]+)", r"\1=***", value, flags=re.IGNORECASE)
    return value[:500]


def _normalize_wire_api(value: str) -> str:
    normalized = str(value or "").strip().lower().replace("-", "_")
    if normalized in {"response", "responses", "openai_responses"}:
        return WIRE_RESPONSES
    return WIRE_CHAT_COMPLETIONS


def _extract_responses_text(data: Any) -> str:
    if not isinstance(data, dict):
        return ""
    output_text = data.get("output_text")
    if isinstance(output_text, str) and output_text.strip():
        return output_text
    parts: list[str] = []
    for output_item in data.get("output") or []:
        if not isinstance(output_item, dict):
            continue
        content = output_item.get("content")
        if isinstance(content, str):
            parts.append(content)
            continue
        if not isinstance(content, list):
            continue
        for content_item in content:
            if not isinstance(content_item, dict):
                continue
            text = content_item.get("text")
            if isinstance(text, str):
                parts.append(text)
            elif isinstance(text, dict):
                nested_text = text.get("value") or text.get("text")
                if isinstance(nested_text, str):
                    parts.append(nested_text)
    return "\n".join(part.strip() for part in parts if part and part.strip())


def _is_usable_provider_translation(source_text: str, translated_text: str, target_lang: str) -> bool:
    translated = str(translated_text or "").strip()
    if not translated:
        return False
    target_code = normalize_language_code(target_lang)
    if target_code == "vi":
        if contains_cjk(translated):
            return False
        if looks_garbled_translation(translated) and not _has_latin_or_vietnamese_letters(translated):
            return False
        if looks_incomplete_vietnamese_translation(translated):
            return False
        if _translation_too_short_for_source(source_text, translated):
            return False
    source = " ".join(str(source_text or "").split()).casefold()
    candidate = " ".join(translated.split()).casefold()
    return not (source and source == candidate and contains_cjk(source))


def _has_latin_or_vietnamese_letters(text: str) -> bool:
    return bool(re.search(r"[A-Za-zÀ-ỹ]", text or ""))


def _suspicious_repeated_translation_indices(
    translations: dict[int, str],
    source_by_index: dict[int, dict[str, Any]],
) -> list[int]:
    if len(translations) < 3:
        return []
    by_translation: dict[str, list[int]] = {}
    for index, text in translations.items():
        normalized = " ".join(str(text or "").split()).casefold()
        if len(normalized) < 12:
            continue
        by_translation.setdefault(normalized, []).append(index)

    repeated: list[int] = []
    for indices in by_translation.values():
        if len(indices) < 3:
            continue
        unique_sources = {
            " ".join(str(source_by_index.get(index, {}).get("text") or "").split()).casefold() for index in indices
        }
        if len(unique_sources) > 1:
            repeated.extend(indices)
    return sorted(repeated)


def _build_video_context_from_items(items: list[dict[str, Any]], *, max_chars: int = 6000) -> str:
    explicit_context = ""
    for item in items:
        explicit_context = str(item.get("video_context") or "").strip()
        if explicit_context:
            return explicit_context[:max_chars]
    lines: list[str] = []
    for item in items:
        try:
            index = int(item.get("index") or len(lines) + 1)
        except (TypeError, ValueError):
            index = len(lines) + 1
        for context_key in ("context_before",):
            for context_item in item.get(context_key) or []:
                if isinstance(context_item, dict):
                    context_text = " ".join(str(context_item.get("text") or "").split())
                    context_index = context_item.get("index", "")
                    if context_text:
                        lines.append(f"{context_index}. {context_text}")
        text = " ".join(str(item.get("text") or "").split())
        if text:
            lines.append(f"{index}. {text}")
        for context_key in ("context_after",):
            for context_item in item.get(context_key) or []:
                if isinstance(context_item, dict):
                    context_text = " ".join(str(context_item.get("text") or "").split())
                    context_index = context_item.get("index", "")
                    if context_text:
                        lines.append(f"{context_index}. {context_text}")
        if sum(len(line) + 1 for line in lines) >= max_chars:
            break
    deduped = list(dict.fromkeys(lines))
    return "\n".join(deduped)[:max_chars]


def _ninerouter_probe_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for item in items:
        if " ".join(str(item.get("text") or "").split()):
            return [dict(item)]
    return [dict(items[0])] if items else []


def _cache_source_text(item: dict[str, Any]) -> str:
    payload = {
        "index": item.get("index"),
        "start_ms": item.get("start_ms"),
        "end_ms": item.get("end_ms"),
        "text": " ".join(str(item.get("text") or "").split()),
        "rewrite_mode": str(item.get("rewrite_mode") or ""),
        "length_policy": str(item.get("length_policy") or ""),
        "context_before": item.get("context_before") or [],
        "context_after": item.get("context_after") or [],
    }
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def _translation_too_short_for_source(source_text: str, translated_text: str) -> bool:
    source = " ".join(str(source_text or "").split())
    translated = " ".join(str(translated_text or "").split())
    if not source or not translated:
        return False
    source_words = re.findall(r"[A-Za-z0-9]+|[\u3400-\u4dbf\u4e00-\u9fff]", source)
    translated_words = re.findall(r"\w+", translated, flags=re.UNICODE)
    if len(source_words) >= 8 and len(translated_words) <= 2:
        return True
    return bool(len(source_words) >= 13 and len(translated_words) <= 3)


def _retry_backoff_seconds(attempt: int, *, base: float = 0.8, cap: float = 8.0) -> float:
    return min(cap, base * (2 ** max(0, int(attempt))))
