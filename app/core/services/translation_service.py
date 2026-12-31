from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.http_retry import is_retryable_http_status, response_retry_reason, run_with_retry
from app.core.models.errors import AppError, ProviderError
from app.core.models.subtitle import SubtitleSegment, SubtitleTrack
from app.core.services.groq_translation_service import (
    GROQ_DEFAULT_MODEL as SHARED_GROQ_DEFAULT_MODEL,
)
from app.core.services.groq_translation_service import (
    GROQ_DEFAULT_REQUEST_TIMEOUT as SHARED_GROQ_DEFAULT_REQUEST_TIMEOUT,
)
from app.core.services.groq_translation_service import (
    GroqTranslationService,
    load_groq_config,
    normalize_groq_translation_model,
)
from app.core.subtitle import SubtitleDocument, SubtitleLine
from app.providers.translation_base import (
    CHINESE_GAME_TRANSLATION_GUIDANCE,
    contains_cjk,
    extract_structured_translation_entries,
    looks_garbled_translation,
    looks_incomplete_vietnamese_translation,
    looks_romanized_cjk_text,
)

logger = logging.getLogger(__name__)


KROUTER_DEFAULT_BASE_URL = "https://api.krouter.net/v1"
KROUTER_DEFAULT_MODEL = "MMOStore-KRouter/cx/gpt-5.4"
GROQ_DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
GROQ_DEFAULT_MODEL = SHARED_GROQ_DEFAULT_MODEL
GROQ_TRANSLATION_MODELS = [
    "qwen/qwen3-32b",
]
AI_TRANSLATION_PROMPT_VERSION = "groq_literal_video_context_v9_structured_vi_semantic_anchors"
GROQ_NON_ZH_PREFERRED_MODELS = [
    "qwen/qwen3-32b",
]
KROUTER_MODEL_CHOICES = [
    *GROQ_TRANSLATION_MODELS,
    "MMOStore-KRouter/cx/gpt-5.4",
    "cx/gpt-5.5-xhigh",
    "cx/gpt-5.5-high",
    "cx/gpt-5.4",
    "cx/gpt-5.3-codex",
]
KROUTER_API_KEY_ENV = "KROUTER_API_KEY"
GROQ_API_KEY_ENV = "GROQ_API_KEY"
DEFAULT_MAX_CHARS_PER_SECOND = 18.0
DEFAULT_MAX_TRANSLATION_RATIO = 3.2
DEFAULT_AI_TRANSLATION_TIMEOUT = SHARED_GROQ_DEFAULT_REQUEST_TIMEOUT


class RetryableProviderError(ProviderError):
    pass


class NonRetryableProviderError(ProviderError):
    pass


def _coerce_positive_int(value: Any, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def _resolve_ai_translation_timeout(settings: Any, *, default: int = DEFAULT_AI_TRANSLATION_TIMEOUT) -> int:
    value = getattr(settings, "ai_translation_timeout", 0) or os.getenv("AI_TRANSLATION_TIMEOUT", "").strip() or default
    return _coerce_positive_int(value, default)


@dataclass(slots=True)
class AiTranslationConfig:
    api_key: str = ""
    base_url: str = KROUTER_DEFAULT_BASE_URL
    model: str = KROUTER_DEFAULT_MODEL
    glossary: str = ""
    cache_dir: str = ""
    chunk_size: int = 30
    overlap: int = 4
    quality_check: bool = True
    timeout: int = DEFAULT_AI_TRANSLATION_TIMEOUT

    @classmethod
    def from_settings(cls, settings: Any, *, api_key: str = "", cache_dir: str = "") -> AiTranslationConfig:
        base_url = getattr(settings, "ai_translation_base_url", KROUTER_DEFAULT_BASE_URL) or KROUTER_DEFAULT_BASE_URL
        is_groq = "groq.com" in str(base_url).lower()
        default_model = GROQ_DEFAULT_MODEL if is_groq else KROUTER_DEFAULT_MODEL
        configured_model = getattr(settings, "ai_translation_model", default_model) or default_model
        if is_groq:
            configured_model = normalize_groq_translation_model(configured_model)
        return cls(
            api_key=api_key,
            base_url=base_url,
            model=configured_model,
            glossary=getattr(settings, "ai_translation_glossary", "") or "",
            cache_dir=cache_dir or getattr(settings, "cache_dir", ""),
            chunk_size=max(1, min(80, int(getattr(settings, "ai_translation_chunk_size", 30) or 30))),
            overlap=max(0, int(getattr(settings, "ai_translation_overlap", 4) or 0)),
            quality_check=bool(getattr(settings, "ai_translation_quality_check", True)),
            timeout=_resolve_ai_translation_timeout(settings),
        )


LANGUAGE_CODE_MAP = {
    "auto": "auto",
    "zh": "zh-CN",
    "zh-cn": "zh-CN",
    "zh-CN": "zh-CN",
    "zh-tw": "zh-TW",
    "zh-TW": "zh-TW",
    "vi": "vi",
    "en": "en",
    "ja": "ja",
    "ko": "ko",
    "fr": "fr",
    "de": "de",
    "es": "es",
}


def normalize_language_code(language: str | None, *, default: str = "auto") -> str:
    if not language:
        return default
    return LANGUAGE_CODE_MAP.get(language, LANGUAGE_CODE_MAP.get(language.lower(), language))


def detect_basic_language(text: str) -> str:
    if any("\u4e00" <= char <= "\u9fff" for char in text):
        return "zh-CN"
    if any("\u3040" <= char <= "\u30ff" for char in text):
        return "ja"
    if any("\uac00" <= char <= "\ud7af" for char in text):
        return "ko"
    if any("\u00c0" <= char <= "\u1ef9" for char in text):
        return "vi"
    if looks_romanized_cjk_text(text):
        return "zh-CN"
    return "en"


def _source_looks_chinese(source_language: str | None, sample: str) -> bool:
    source = normalize_language_code(source_language, default="auto").lower()
    if source.startswith("zh"):
        return True
    if source not in {"", "auto"}:
        return False
    return contains_cjk(sample) or looks_romanized_cjk_text(sample)


def _translation_too_short_for_source(source_text: str, translated_text: str) -> bool:
    source = " ".join(str(source_text or "").split())
    translated = " ".join(str(translated_text or "").split())
    if not source or not translated:
        return False
    source_units = re.findall(r"[A-Za-z0-9]+|[\u3400-\u4dbf\u4e00-\u9fff]", source)
    translated_units = re.findall(r"\w+", translated, flags=re.UNICODE)
    if len(source_units) >= 8 and len(translated_units) <= 2:
        return True
    return bool(len(source_units) >= 13 and len(translated_units) <= 3)


def _retry_backoff_seconds(attempt: int, *, base: float = 0.8, cap: float = 8.0) -> float:
    return min(cap, base * (2 ** max(0, int(attempt))))


def _suspicious_repeated_translation_indices(
    translations: dict[int, str],
    request_segments: Any,
) -> list[int]:
    if len(translations) < 3 or not isinstance(request_segments, list):
        return []
    source_by_index: dict[int, str] = {}
    for item in request_segments:
        if not isinstance(item, dict):
            continue
        try:
            index = int(item.get("index"))
        except (TypeError, ValueError):
            continue
        source_by_index[index] = " ".join(str(item.get("text") or item.get("source") or "").split()).casefold()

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
        unique_sources = {source_by_index.get(index, "") for index in indices}
        if len(unique_sources) > 1:
            repeated.extend(indices)
    return sorted(repeated)


class TranslationService(ABC):
    batch_size = 1
    max_batch_chars = 1200

    @abstractmethod
    def detect_language(self, text: str) -> str:
        raise NotImplementedError

    @abstractmethod
    def translate_text(self, text: str, target_language: str, source_language: str | None = None) -> str:
        raise NotImplementedError

    def translate_texts(
        self,
        texts: list[str],
        target_language: str,
        source_language: str | None = None,
    ) -> list[str]:
        return [self.translate_text(text, target_language, source_language) for text in texts]

    def translate_track(
        self,
        track: SubtitleTrack,
        target_language: str,
        *,
        source_language: str | None = None,
        retries: int = 2,
        on_progress: Callable[[int, int, float], None] | None = None,
        on_log: Callable[[str], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
        should_pause: Callable[[], bool] | None = None,
    ) -> SubtitleTrack:
        translated_segments: list[SubtitleSegment] = []
        target_language = normalize_language_code(target_language, default="vi")
        source_language = normalize_language_code(source_language, default="auto")
        total = len(track.segments)
        started_at = time.monotonic()
        if on_progress:
            on_progress(0, total, 0.0)
        completed = 0
        for batch in self._segment_batches(track.segments):
            self._wait_if_paused(should_pause, should_cancel)
            if should_cancel and should_cancel():
                raise AppError("Đã hủy dá‹ch phụ đá")
            translated_texts: list[str] = []
            for attempt in range(retries + 1):
                self._wait_if_paused(should_pause, should_cancel)
                if should_cancel and should_cancel():
                    raise AppError("Đã hủy dá‹ch phụ đá")
                try:
                    translated_texts = self.translate_texts(
                        [segment.text for segment in batch],
                        target_language,
                        source_language,
                    )
                    break
                except Exception as exc:
                    logger.exception("Dá‹ch mứt làphụ đá thất bại; lần thử=%s", attempt + 1)
                    if attempt >= retries:
                        if len(batch) <= 1:
                            first_segment = batch[0]
                            raise ProviderError(
                                f"Dá‹ch thất bại áŸ làbắt đầu {first_segment.start_ms} ms: {exc}"
                            ) from exc
                        if on_log:
                            on_log(
                                f"[translate] batch_fallback_line_by_line start_ms={batch[0].start_ms} "
                                f"size={len(batch)} reason={exc}"
                            )
                        translated_texts = self._translate_batch_line_by_line(
                            batch,
                            target_language,
                            source_language,
                            retries=retries,
                            should_cancel=should_cancel,
                            should_pause=should_pause,
                        )
                        break
                    delay = _retry_backoff_seconds(attempt)
                    if on_log:
                        on_log(f"[translate] batch_retry={attempt + 1}/{retries + 1} sleep={delay:.1f}s reason={exc}")
                    time.sleep(delay)
            if len(translated_texts) != len(batch):
                raise ProviderError("Bứ dá‹ch trả vá sai số dÃng so với làphụ đá")
            for segment, translated in zip(batch, translated_texts, strict=True):
                translated_segments.append(
                    SubtitleSegment(segment.start_ms, segment.end_ms, segment.text, translation=translated)
                )
            completed += len(batch)
            if on_progress:
                on_progress(completed, total, time.monotonic() - started_at)
        return SubtitleTrack(
            language=target_language, name=f"Bản dá‹ch {target_language}", segments=translated_segments
        )

    def _translate_batch_line_by_line(
        self,
        batch: list[SubtitleSegment],
        target_language: str,
        source_language: str | None,
        *,
        retries: int,
        should_cancel: Callable[[], bool] | None,
        should_pause: Callable[[], bool] | None,
    ) -> list[str]:
        translated_texts: list[str] = []
        for segment in batch:
            for attempt in range(retries + 1):
                self._wait_if_paused(should_pause, should_cancel)
                if should_cancel and should_cancel():
                    raise AppError("Đã hủy dá‹ch phụ đá")
                try:
                    translated = self.translate_texts([segment.text], target_language, source_language)
                    if len(translated) != 1:
                        raise ProviderError("Bứ dá‹ch trả vá sai số dÃng khi dá‹ch từng dÃng")
                    translated_texts.append(translated[0])
                    break
                except Exception as exc:
                    if attempt >= retries:
                        raise ProviderError(
                            f"Dá‹ch thất bại áŸ dÃng bắt đầu {segment.start_ms} ms: {exc}"
                        ) from exc
                    time.sleep(_retry_backoff_seconds(attempt))
        return translated_texts

    def _wait_if_paused(
        self,
        should_pause: Callable[[], bool] | None,
        should_cancel: Callable[[], bool] | None,
    ) -> None:
        while should_pause and should_pause():
            if should_cancel and should_cancel():
                raise AppError("Đã hủy dá‹ch phụ đá")
            time.sleep(0.2)

    def _segment_batches(self, segments: list[SubtitleSegment]) -> list[list[SubtitleSegment]]:
        batches: list[list[SubtitleSegment]] = []
        batch: list[SubtitleSegment] = []
        batch_chars = 0
        for segment in segments:
            text_chars = len(segment.text)
            if batch and (len(batch) >= self.batch_size or batch_chars + text_chars > self.max_batch_chars):
                batches.append(batch)
                batch = []
                batch_chars = 0
            batch.append(segment)
            batch_chars += text_chars
        if batch:
            batches.append(batch)
        return batches


class GoogleHttpTranslationService(TranslationService):
    """Dá‹ch thật qua endpoint Google Translate cÃng khai, cần ká¿t nối mạng."""

    endpoint = "https://translate.googleapis.com/translate_a/single"
    batch_size = 40
    batch_delimiter = "###REVIEWPHIM_LINE###"

    def __init__(self, timeout: int = 15):
        self.timeout = timeout

    def detect_language(self, text: str) -> str:
        return detect_basic_language(text)

    def translate_text(self, text: str, target_language: str, source_language: str | None = None) -> str:
        if not text.strip():
            return ""
        source = normalize_language_code(source_language, default="auto")
        target = normalize_language_code(target_language, default="vi")
        if source == target:
            return text
        try:
            import requests
        except ImportError as exc:
            raise ProviderError("ChÆa cài requests đề dá‹ch qua Google") from exc

        params = {
            "client": "gtx",
            "sl": source,
            "tl": target,
            "dt": "t",
            "q": text,
        }
        response = run_with_retry(
            lambda: requests.get(self.endpoint, params=params, timeout=self.timeout),
            attempts=3,
            context="Google Translate",
            should_retry_result=lambda item: is_retryable_http_status(getattr(item, "status_code", 0)),
            result_reason=response_retry_reason,
            on_retry=lambda message: logger.info(message),
        )
        if is_retryable_http_status(response.status_code):
            raise ProviderError(
                f"Google Translate tạm lỗi/rate limit HTTP {response.status_code}: {response.text[:300]}"
            )
        if response.status_code >= 400:
            raise ProviderError(f"Google Translate HTTP {response.status_code}: {response.text[:500]}")
        data: Any = response.json()
        translated = "".join(part[0] for part in data[0] if part and part[0])
        if not translated.strip():
            raise ProviderError("Google Translate khÃng trả vá bản dá‹ch")
        return translated

    def translate_texts(
        self,
        texts: list[str],
        target_language: str,
        source_language: str | None = None,
    ) -> list[str]:
        if not texts:
            return []
        source = normalize_language_code(source_language, default="auto")
        target = normalize_language_code(target_language, default="vi")
        if source == target:
            return texts

        translated_texts = [""] * len(texts)
        non_empty_items = [(index, text) for index, text in enumerate(texts) if text.strip()]
        if not non_empty_items:
            return translated_texts
        if len(non_empty_items) == 1:
            index, text = non_empty_items[0]
            translated_texts[index] = self.translate_text(text, target, source)
            return translated_texts

        joined_text = f"\n{self.batch_delimiter}\n".join(text for _index, text in non_empty_items)
        translated_joined = self.translate_text(joined_text, target, source)
        parts = [part.strip() for part in translated_joined.split(self.batch_delimiter)]
        if len(parts) != len(non_empty_items):
            logger.warning("Google khÃng giữ đÆợc delimiter khi dá‹ch theo lÃ; quay vá dá‹ch từng dÃng")
            return super().translate_texts(texts, target, source)

        for (index, _text), translated in zip(non_empty_items, parts, strict=True):
            translated_texts[index] = translated
        return translated_texts


class KRouterAiTranslationService(TranslationService):
    batch_size = 50
    max_batch_chars = 8000

    def __init__(self, config: AiTranslationConfig):
        self.config = config
        self.base_url = (config.base_url or KROUTER_DEFAULT_BASE_URL).rstrip("/")
        is_groq = "groq.com" in self.base_url.lower()
        default_model = GROQ_DEFAULT_MODEL if is_groq else KROUTER_DEFAULT_MODEL
        self.model = (
            normalize_groq_translation_model(config.model or default_model)
            if is_groq
            else config.model or default_model
        )
        self.api_key = config.api_key.strip()
        self.chunk_size = max(1, min(80, int(config.chunk_size or 30)))
        self.overlap = max(0, min(5, int(config.overlap or 0), self.chunk_size - 1))
        self.timeout = max(15, int(config.timeout or 90))
        self.cache_dir = Path(config.cache_dir) / "ai_translation"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._active_source_language = "auto"
        self._active_target_language = "vi"
        self._video_context = ""
        self._groq_runtime: GroqTranslationService | None = None

    def detect_language(self, text: str) -> str:
        return detect_basic_language(text)

    def translate_text(self, text: str, target_language: str, source_language: str | None = None) -> str:
        track = SubtitleTrack(
            language=source_language or "auto",
            segments=[SubtitleSegment(0, 1000, text)],
        )
        translated = self.translate_track(track, target_language, source_language=source_language)
        return translated.segments[0].translation if translated.segments else ""

    def check_usage(self) -> dict[str, Any]:
        self._require_api_key()
        models = self._request("GET", f"{self.base_url}/models", allow_json_error=True)
        usage: dict[str, Any] = {}
        try:
            usage = self._request("GET", f"{self.base_url}/usage", allow_json_error=True)
        except Exception as exc:
            usage = {"available": False, "message": str(exc)}
        model_count = len(models.get("data") or []) if isinstance(models, dict) else 0
        return {
            "ok": True,
            "base_url": self.base_url,
            "model": self.model,
            "model_count": model_count,
            "usage": usage,
        }

    def test_translate_sample(self, text: str = "Hello, welcome back to the movie recap.") -> str:
        return self.translate_text(text, "vi", "en")

    def translate_track(
        self,
        track: SubtitleTrack,
        target_language: str,
        *,
        source_language: str | None = None,
        retries: int = 2,
        on_progress: Callable[[int, int, float], None] | None = None,
        on_log: Callable[[str], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
        should_pause: Callable[[], bool] | None = None,
    ) -> SubtitleTrack:
        self._require_api_key()
        if "groq.com" in self.base_url.lower():
            return self._translate_track_with_groq(
                track,
                target_language,
                source_language=source_language,
                on_progress=on_progress,
                on_log=on_log,
                should_cancel=should_cancel,
                should_pause=should_pause,
            )
        target_language = normalize_language_code(target_language, default="vi")
        source_language = normalize_language_code(source_language, default="auto")
        sorted_segments = track.sorted_segments()
        self._active_source_language = source_language
        self._active_target_language = target_language
        self._video_context = self._build_video_context(sorted_segments)
        total = len(sorted_segments)
        started_at = time.monotonic()
        if on_progress:
            on_progress(0, total, 0.0)
        if total == 0:
            return SubtitleTrack(language=target_language, name=f"Bản dá‹ch {target_language}", segments=[])

        cache_path = self._cache_path(track, target_language, source_language)
        if cache_path.exists():
            try:
                cached = SubtitleTrack.from_dict(json.loads(cache_path.read_text(encoding="utf-8")))
            except Exception as exc:
                if on_log:
                    on_log(f"[ai-translate] cache_invalid={cache_path} reason={exc}")
            else:
                if on_log:
                    on_log(f"[ai-translate] cache_reused={cache_path}")
                if on_progress:
                    on_progress(total, total, time.monotonic() - started_at)
                return cached

        translations: dict[int, str] = {}
        chunks = self._chunks(sorted_segments)
        for chunk_index, chunk in enumerate(chunks, start=1):
            self._wait_if_paused(should_pause, should_cancel)
            if should_cancel and should_cancel():
                raise AppError("Đã hủy dá‹ch phụ đá")
            core_indices = self._core_indices_for_chunk(chunks, chunk_index - 1)
            chunk_meta = self._chunk_cache_meta(cache_path, chunk_index, chunk, target_language, source_language)
            chunk_cache_path = self._chunk_cache_path(cache_path, chunk_meta)
            chunk_result = self._load_chunk_cache(chunk_cache_path, chunk_meta)
            if chunk_result is not None:
                for item_index in core_indices:
                    if item_index in chunk_result:
                        translations[item_index] = chunk_result[item_index]
                if on_log:
                    on_log(
                        f"[ai-translate] chunk_cache_reused chunk={chunk_index}/{len(chunks)} path={chunk_cache_path}"
                    )
                if on_progress:
                    on_progress(min(total, len(translations)), total, time.monotonic() - started_at)
                continue
            try:
                chunk_result = self._translate_chunk(
                    chunk,
                    target_language,
                    source_language,
                    should_cancel=should_cancel,
                    should_pause=should_pause,
                    on_log=on_log,
                )
            except ProviderError as exc:
                if len(chunk) <= 1:
                    raise
                if on_log:
                    on_log(
                        f"[ai-translate] chunk_retry_fallback chunk={chunk_index}/{len(chunks)} "
                        f"size={len(chunk)} reason={exc}"
                    )
                chunk_result = self._translate_chunk_line_by_line(
                    chunk,
                    target_language,
                    source_language,
                    should_cancel=should_cancel,
                    should_pause=should_pause,
                    on_log=on_log,
                )
            self._write_chunk_cache(chunk_cache_path, chunk_meta, chunk_result)
            if on_log:
                on_log(f"[ai-translate] chunk_cache_saved chunk={chunk_index}/{len(chunks)} path={chunk_cache_path}")
            for item_index in core_indices:
                if item_index in chunk_result:
                    translations[item_index] = chunk_result[item_index]
            completed = min(total, len(translations))
            if on_progress:
                on_progress(completed, total, time.monotonic() - started_at)

        missing = [index for index in range(total) if index not in translations]
        if missing:
            raise ProviderError(f"AI thiá¿u bản dá‹ch cho dÃng: {missing[:10]}")

        translated_track = SubtitleTrack(
            language=target_language,
            name=f"Bản dá‹ch AI {target_language}",
            segments=[
                SubtitleSegment(
                    segment.start_ms,
                    segment.end_ms,
                    segment.text,
                    translation=translations[index].strip(),
                )
                for index, segment in enumerate(sorted_segments)
            ],
            style=dict(track.style),
        )
        if self.config.quality_check:
            translated_track = self._quality_check_track(
                translated_track,
                target_language,
                source_language,
                on_log=on_log,
                should_cancel=should_cancel,
                should_pause=should_pause,
            )
        tmp_cache_path = cache_path.with_suffix(cache_path.suffix + ".tmp")
        tmp_cache_path.write_text(
            json.dumps(translated_track.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        tmp_cache_path.replace(cache_path)
        if on_log:
            on_log(f"[ai-translate] cache_saved={cache_path}")
        if on_progress:
            on_progress(total, total, time.monotonic() - started_at)
        return translated_track

    def _translate_track_with_groq(
        self,
        track: SubtitleTrack,
        target_language: str,
        *,
        source_language: str | None = None,
        on_progress: Callable[[int, int, float], None] | None = None,
        on_log: Callable[[str], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
        should_pause: Callable[[], bool] | None = None,
    ) -> SubtitleTrack:
        target_language = normalize_language_code(target_language, default="vi")
        source_language = normalize_language_code(source_language, default="auto")
        document = SubtitleDocument(
            [
                SubtitleLine(
                    index=index + 1,
                    start_ms=segment.start_ms,
                    end_ms=segment.end_ms,
                    text=segment.text,
                )
                for index, segment in enumerate(track.sorted_segments())
            ],
            language=source_language,
        )
        translated_document = self._groq_runtime_provider().translate_document(
            document,
            target_language=target_language,
            source_language=source_language,
            progress_callback=lambda progress: self._emit_groq_progress(progress, on_progress),
            on_log=on_log,
            should_cancel=should_cancel,
            wait_if_paused=lambda: self._wait_if_paused(should_pause, should_cancel),
            batch_size=self.chunk_size,
        )
        return SubtitleTrack(
            language=target_language,
            name=f"Bản dịch AI {target_language}",
            segments=[
                SubtitleSegment(
                    start_ms=line.start_ms,
                    end_ms=line.end_ms,
                    text=line.text,
                    translation=line.translation,
                )
                for line in translated_document.lines
            ],
            style=dict(track.style),
        )

    def _groq_runtime_provider(self) -> GroqTranslationService:
        if self._groq_runtime is None:
            runtime_config = load_groq_config(
                api_key=self.api_key,
                base_url=self.base_url,
                model=self.model or SHARED_GROQ_DEFAULT_MODEL,
                cache_dir=str(self.cache_dir),
                overrides={
                    "batch_size": self.chunk_size,
                    "batch_overlap": self.overlap,
                    "use_translation_cache": True,
                    "auto_repair_batches": True,
                    "request_timeout": self.timeout,
                },
            )
            self._groq_runtime = GroqTranslationService(runtime_config)
        return self._groq_runtime

    def _emit_groq_progress(
        self,
        progress: Any,
        callback: Callable[[int, int, float], None] | None,
    ) -> None:
        if not callback or progress is None:
            return
        try:
            callback(int(progress.done or 0), int(progress.total or 0), 0.0)
        except Exception:
            return

    def _translate_chunk(
        self,
        chunk: list[tuple[int, SubtitleSegment]],
        target_language: str,
        source_language: str,
        *,
        should_cancel: Callable[[], bool] | None,
        should_pause: Callable[[], bool] | None,
        on_log: Callable[[str], None] | None,
    ) -> dict[int, str]:
        payload = {
            "target_language": target_language,
            "source_language": source_language,
            "glossary": self._parse_glossary(),
            "video_context": self._video_context,
            "segments": [
                {
                    "index": index,
                    "start_ms": segment.start_ms,
                    "end_ms": segment.end_ms,
                    "text": segment.text,
                }
                for index, segment in chunk
            ],
        }
        user_prompt = (
            f"Translate the requested subtitle segments to {target_language} with literal, context-correct meaning.\n"
            "Return JSON only.\n"
            "For Vietnamese output, return an array or top-level 'segments' array.\n"
            "Each item must include these fields: id, full_vi, anchors_preserved, dropped, needs_review, reason.\n"
            "Use the same id value as the input index.\n"
            "Keep every index/start_ms/end_ms unchanged. Do not merge, remove, reorder, or duplicate lines.\n"
            "Take a careful context pass before translating; accuracy is more important than speed.\n"
            "Use video_context and neighboring segments only to resolve pronouns, intent, names, and ambiguous ASR/OCR.\n"
            "Preserve names, numbers, facts, speaker intent, emotional tone, and who does what to whom.\n"
            "Do not summarize, add commentary, invent details, change tone, or drop core meaning to make a line shorter.\n"
            "Keep wording concise enough for subtitles and TTS, but prefer correct meaning over excessive shortening.\n"
            "Preserve semantic anchors: subject, action, object, named entities, numbers, time, negation, question, command, and punchline.\n"
            "Only drop filler such as yo/okay/uh/ah or meaningless repetition; do not drop action/object.\n"
            "Examples: 'hold my poodle' must keep the hold+poodle meaning; 'Santa's coming' must keep Santa/Noel arriving.\n"
            "Example: 'I need to speak to Liz' must still keep needing to speak/meet Liz.\n"
            "If the source is pinyin/romanized Mandarin, infer the spoken Chinese meaning and translate it; keep only clear proper names.\n"
            "For Vietnamese output, use natural Vietnamese Latin script and consistent pronouns across the video.\n"
            f"{CHINESE_GAME_TRANSLATION_GUIDANCE}\n"
            f"{json.dumps(payload, ensure_ascii=False)}"
        )
        data = self._chat_json(user_prompt, should_cancel=should_cancel, should_pause=should_pause, on_log=on_log)
        data["_request_segments"] = payload["segments"]
        return self._validate_translation_payload(data, [index for index, _segment in chunk], target_language)

    def _translate_chunk_line_by_line(
        self,
        chunk: list[tuple[int, SubtitleSegment]],
        target_language: str,
        source_language: str,
        *,
        should_cancel: Callable[[], bool] | None,
        should_pause: Callable[[], bool] | None,
        on_log: Callable[[str], None] | None,
    ) -> dict[int, str]:
        translations: dict[int, str] = {}
        for index, segment in chunk:
            single_result = self._translate_chunk(
                [(index, segment)],
                target_language,
                source_language,
                should_cancel=should_cancel,
                should_pause=should_pause,
                on_log=on_log,
            )
            translations.update(single_result)
        return translations

    def _quality_check_track(
        self,
        track: SubtitleTrack,
        target_language: str,
        source_language: str,
        *,
        on_log: Callable[[str], None] | None,
        should_cancel: Callable[[], bool] | None,
        should_pause: Callable[[], bool] | None,
    ) -> SubtitleTrack:
        segments = track.sorted_segments()
        corrections: dict[int, str] = {}
        for chunk in self._chunks(segments):
            self._wait_if_paused(should_pause, should_cancel)
            if should_cancel and should_cancel():
                raise AppError("Đã hủy kiềm tra chất lÆợng bản dá‹ch")
            payload = {
                "target_language": target_language,
                "source_language": source_language,
                "glossary": self._parse_glossary(),
                "video_context": self._video_context,
                "segments": [
                    {
                        "index": index,
                        "start_ms": segment.start_ms,
                        "end_ms": segment.end_ms,
                        "source": segment.text,
                        "translation": segment.translation,
                    }
                    for index, segment in chunk
                ],
            }
            prompt = (
                "Quality-check these subtitle translations against the source and full video context. "
                "Fix only lines that are missing, too short, incomplete, wrong meaning, wrong pronoun, repeated, "
                "overly loose, still romanized Chinese/pinyin, or not in the target language. "
                "Keep every line literal and context-correct; do not rewrite into commentary. "
                "For Chinese game subtitles, catch slang/game terms and phrases split across line breaks. "
                f"{CHINESE_GAME_TRANSLATION_GUIDANCE} "
                "Return all lines in the chunk as JSON only with a top-level 'segments' array.\n"
                f"{json.dumps(payload, ensure_ascii=False)}"
            )
            data = self._chat_json(prompt, should_cancel=should_cancel, should_pause=should_pause, on_log=on_log)
            data["_request_segments"] = payload["segments"]
            chunk_corrections = self._validate_translation_payload(
                data, [index for index, _segment in chunk], target_language
            )
            corrections.update(chunk_corrections)

        fixed_segments: list[SubtitleSegment] = []
        for index, segment in enumerate(segments):
            fixed = (corrections.get(index) or segment.translation).strip()
            if fixed != segment.translation.strip() and on_log:
                on_log(f"[ai-translate] qc_fixed_line={index + 1} before={segment.translation!r} after={fixed!r}")
            fixed_segments.append(SubtitleSegment(segment.start_ms, segment.end_ms, segment.text, fixed))
        return SubtitleTrack(language=track.language, name=track.name, segments=fixed_segments, style=dict(track.style))

    def _chat_json(
        self,
        user_prompt: str,
        *,
        should_cancel: Callable[[], bool] | None,
        should_pause: Callable[[], bool] | None,
        on_log: Callable[[str], None] | None,
    ) -> dict[str, Any]:
        system_prompt = (
            "You are a professional film/video subtitle translator. Translate literally, accurately, and in context. "
            "Preserve meaning, speaker intent, names, facts, and pronouns. Prefer correct contextual meaning over speed. "
            "For Chinese game subtitles, resolve slang and line-break splits before translating. "
            "Return JSON only."
        )
        models = self._candidate_models()
        last_error: Exception | None = None
        for model_index, model in enumerate(models, start=1):
            payload = {
                "model": model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0.0,
                "max_tokens": 8192,
            }
            if "groq.com" not in self.base_url.lower():
                payload["response_format"] = {"type": "json_object"}
            if on_log and len(models) > 1:
                on_log(f"[ai-translate] model_try={model_index}/{len(models)} model={model}")
            for attempt in range(1, 4):
                self._wait_if_paused(should_pause, should_cancel)
                if should_cancel and should_cancel():
                    raise AppError("Da huy dich phu de")
                try:
                    response = self._request(
                        "POST",
                        f"{self.base_url}/chat/completions",
                        json_payload=payload,
                        on_log=on_log,
                    )
                    usage = response.get("usage") if isinstance(response, dict) else None
                    if usage and on_log:
                        on_log(f"[ai-translate] model={model} usage={json.dumps(usage, ensure_ascii=False)}")
                    cost = response.get("cost") if isinstance(response, dict) else None
                    if cost and on_log:
                        on_log(f"[ai-translate] model={model} cost={json.dumps(cost, ensure_ascii=False)}")
                    content = response.get("choices", [{}])[0].get("message", {}).get("content", "")
                    return self._parse_json_content(content)
                except (NonRetryableProviderError, RetryableProviderError) as exc:
                    last_error = exc
                    if on_log:
                        on_log(f"[ai-translate] model_failed model={model} reason={exc}")
                    break
                except Exception as exc:
                    last_error = exc
                    if attempt >= 3:
                        if on_log:
                            on_log(f"[ai-translate] model_invalid_output model={model} reason={exc}")
                        break
                    delay = _retry_backoff_seconds(attempt - 1)
                    if on_log:
                        on_log(f"[ai-translate] retry={attempt}/3 model={model} sleep={delay:.1f}s reason={exc}")
                    time.sleep(delay)
        raise ProviderError(f"AI tra ket qua khong hop le sau khi thu {len(models)} model: {last_error}")

    def _candidate_models(self) -> list[str]:
        configured = (self.model or "").strip()
        if "groq.com" not in self.base_url.lower():
            return [configured or KROUTER_DEFAULT_MODEL]
        is_zh_to_vi = normalize_language_code(
            self._active_target_language, default="vi"
        ) == "vi" and _source_looks_chinese(
            self._active_source_language,
            self._video_context,
        )
        models = list(GROQ_TRANSLATION_MODELS if is_zh_to_vi else GROQ_NON_ZH_PREFERRED_MODELS)
        if configured and configured not in models:
            models.insert(0, configured)
        elif configured and not is_zh_to_vi and configured != GROQ_DEFAULT_MODEL:
            models = [configured, *[model for model in models if model != configured]]
        return list(dict.fromkeys(models))

    def _build_video_context(self, segments: list[SubtitleSegment], *, max_chars: int = 6000) -> str:
        lines: list[str] = []
        total = len(segments)
        if total <= 120:
            selected = list(enumerate(segments, start=1))
        else:
            head = list(enumerate(segments[:50], start=1))
            middle_start = max(50, total // 2 - 20)
            middle = list(enumerate(segments[middle_start : middle_start + 40], start=middle_start + 1))
            tail_start = max(middle_start + 40, total - 50)
            tail = list(enumerate(segments[tail_start:], start=tail_start + 1))
            selected = head + middle + tail
        for index, segment in selected:
            text = " ".join(str(segment.text or "").split())
            if text:
                lines.append(f"{index}. {text}")
            if sum(len(line) + 1 for line in lines) >= max_chars:
                break
        return "\n".join(lines)[:max_chars]

    def _request(
        self,
        method: str,
        url: str,
        *,
        json_payload: dict[str, Any] | None = None,
        allow_json_error: bool = False,
        on_log: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        try:
            import requests
        except ImportError as exc:
            raise ProviderError("ChÆa cài requests đề gọi KRouter") from exc
        headers = {"Authorization": f"Bearer {self.api_key}"}
        if json_payload is not None:
            headers["Content-Type"] = "application/json"
        retry_log = on_log or (lambda message: logger.info(message))
        try:
            response = run_with_retry(
                lambda: requests.request(
                    method,
                    url,
                    headers=headers,
                    json=json_payload,
                    timeout=self.timeout,
                ),
                attempts=3,
                context=f"KRouter {method}",
                should_retry_result=lambda item: is_retryable_http_status(getattr(item, "status_code", 0)),
                result_reason=response_retry_reason,
                on_retry=retry_log,
            )
        except requests.RequestException as exc:
            raise RetryableProviderError(f"Loi mang khi goi KRouter sau khi retry: {exc}") from exc
            raise ProviderError(f"Lỗi mạng khi gọi KRouter: {exc}") from exc
        if is_retryable_http_status(response.status_code):
            raise RetryableProviderError(
                f"AI translation tam loi/rate limit HTTP {response.status_code}: {response.text[:300]}"
            )
        if response.status_code >= 400:
            raise NonRetryableProviderError(f"KRouter HTTP {response.status_code}: {response.text[:500]}")
        try:
            data = response.json()
        except ValueError as exc:
            if allow_json_error:
                return {"raw": response.text}
            raise ProviderError("KRouter khÃng trả JSON hợp lể") from exc
        return data if isinstance(data, dict) else {"data": data}

    def _parse_json_content(self, content: str) -> dict[str, Any]:
        text = (content or "").strip()
        if text.startswith("```"):
            text = re.sub(r"^```(?:json)?", "", text, flags=re.IGNORECASE).strip()
            text = re.sub(r"```$", "", text).strip()
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            start = text.find("{")
            end = text.rfind("}")
            if start < 0 or end <= start:
                raise ProviderError("AI khÃng trả JSON") from exc
            data = json.loads(text[start : end + 1])
        if isinstance(data, list):
            return {"segments": data}
        if not isinstance(data, dict):
            raise ProviderError("JSON AI khÃng phải object")
        return data

    def _validate_translation_payload(
        self,
        data: dict[str, Any],
        expected_indices: list[int],
        target_language: str = "vi",
    ) -> dict[int, str]:
        entries = extract_structured_translation_entries(data)
        if not entries:
            raise ProviderError("JSON AI thiáÂÂu máÂÂng segments")
        expected_set = set(expected_indices)
        translations: dict[int, str] = {}
        duplicates: set[int] = set()
        unexpected: list[int] = []
        for item in entries:
            index = int(item["index"])
            if index not in expected_set:
                unexpected.append(index)
                continue
            translation = str(item.get("translation") or "").strip()
            if translation:
                if index in translations:
                    duplicates.add(index)
                translations[index] = translation
        if duplicates:
            raise ProviderError(f"JSON AI trung index: {sorted(duplicates)[:10]}")
        if unexpected:
            raise ProviderError(f"JSON AI tráÂÂ váÂÂ index ngoÃƒÂi chunk: {unexpected[:10]}")
        missing = [index for index in expected_indices if index not in translations]
        if missing:
            raise ProviderError(f"JSON AI thiáÂÂu dÃƒÂng: {missing[:10]}")
        repeated = _suspicious_repeated_translation_indices(translations, data.get("_request_segments") or [])
        if repeated:
            raise ProviderError(f"JSON AI trả bản dá‹ch trùng bất thÆáng: {repeated[:10]}")
        validated: dict[int, str] = {}
        for index in expected_indices:
            validated[index] = self._validate_translation_text(
                index=index,
                translation=translations[index],
                payload=data,
                target_language=target_language,
            )
        return validated

    def _validate_translation_text(
        self,
        *,
        index: int,
        translation: str,
        payload: dict[str, Any],
        target_language: str,
    ) -> str:
        text = translation.strip()
        if not text:
            raise ProviderError(f"JSON AI trá vá báÂÂn dá‹ch rá—ng cho dÃÂng {index}")
        target_is_vi = normalize_language_code(target_language, default="vi") == "vi"
        if target_is_vi:
            if contains_cjk(text) or looks_garbled_translation(text):
                raise ProviderError(f"Ban dich tieng Viet con loi/pinyin/ky tu la o dong {index}")
            if looks_incomplete_vietnamese_translation(text):
                raise ProviderError(f"Ban dich tieng Viet bi cut/cau chua tron nghia o dong {index}")
        source_text = ""
        start_ms = 0
        end_ms = 0
        for item in payload.get("_request_segments") or []:
            if not isinstance(item, dict):
                continue
            try:
                item_index = int(item.get("index"))
            except (TypeError, ValueError):
                continue
            if item_index != index:
                continue
            source_text = str(item.get("text") or item.get("source") or "")
            start_ms = int(item.get("start_ms") or 0)
            end_ms = int(item.get("end_ms") or 0)
            break
        if source_text and len(text) > max(20, int(len(source_text) * DEFAULT_MAX_TRANSLATION_RATIO)):
            raise ProviderError(f"BáÂÂn dá‹ch quàdÃÂi áÂÅ dÃÂng {index}")
        if target_is_vi and source_text and _translation_too_short_for_source(source_text, text):
            raise ProviderError(f"Ban dich tieng Viet qua ngan/sai ngu canh o dong {index}")
        duration_ms = max(end_ms - start_ms, 0)
        if duration_ms > 0:
            cps = len(text.replace(" ", "")) / max(duration_ms / 1000, 0.1)
            if cps > DEFAULT_MAX_CHARS_PER_SECOND:
                raise ProviderError(f"BáÂÂn dá‹ch quàdÃÂi so vá›i timecode áÂÅ dÃÂng {index}")
        return text

    def _chunks(self, segments: list[SubtitleSegment]) -> list[list[tuple[int, SubtitleSegment]]]:
        indexed = list(enumerate(segments))
        step = max(1, self.chunk_size - self.overlap)
        chunks: list[list[tuple[int, SubtitleSegment]]] = []
        start = 0
        while start < len(indexed):
            chunks.append(indexed[start : start + self.chunk_size])
            if start + self.chunk_size >= len(indexed):
                break
            start += step
        return chunks

    def _core_indices_for_chunk(
        self,
        chunks: list[list[tuple[int, SubtitleSegment]]],
        chunk_position: int,
    ) -> list[int]:
        chunk = chunks[chunk_position]
        if chunk_position == 0:
            return [index for index, _segment in chunk]
        skip = min(self.overlap, len(chunk))
        return [index for index, _segment in chunk[skip:]]

    def _parse_glossary(self) -> dict[str, str]:
        glossary: dict[str, str] = {}
        for raw_line in (self.config.glossary or "").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if "=>" in line:
                source, target = line.split("=>", 1)
            elif "=" in line:
                source, target = line.split("=", 1)
            else:
                continue
            source = source.strip()
            target = target.strip()
            if source and target:
                glossary[source] = target
        return glossary

    def _cache_path(self, track: SubtitleTrack, target_language: str, source_language: str) -> Path:
        payload = {
            "track": [
                {
                    "start_ms": segment.start_ms,
                    "end_ms": segment.end_ms,
                    "text": segment.text,
                }
                for segment in track.sorted_segments()
            ],
            "target": target_language,
            "source": source_language,
            "model": self.model,
            "base_url": self.base_url,
            "glossary": self.config.glossary,
            "chunk_size": self.chunk_size,
            "overlap": self.overlap,
            "quality_check": self.config.quality_check,
            "prompt_version": AI_TRANSLATION_PROMPT_VERSION,
        }
        key = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:24]
        return self.cache_dir / f"krouter_translation_{key}.json"

    def _chunk_cache_meta(
        self,
        cache_path: Path,
        chunk_index: int,
        chunk: list[tuple[int, SubtitleSegment]],
        target_language: str,
        source_language: str,
    ) -> dict[str, Any]:
        return {
            "version": 2,
            "track_cache": cache_path.stem,
            "chunk_index": chunk_index,
            "target": target_language,
            "source": source_language,
            "model": self.model,
            "base_url": self.base_url,
            "glossary": self.config.glossary,
            "prompt_version": AI_TRANSLATION_PROMPT_VERSION,
            "segments": [
                {
                    "index": index,
                    "start_ms": segment.start_ms,
                    "end_ms": segment.end_ms,
                    "text": segment.text,
                }
                for index, segment in chunk
            ],
        }

    def _chunk_cache_path(self, cache_path: Path, meta: dict[str, Any]) -> Path:
        digest = hashlib.sha1(json.dumps(meta, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]
        chunk_dir = cache_path.parent / f"{cache_path.stem}_chunks"
        return chunk_dir / f"chunk_{int(meta.get('chunk_index') or 0):04d}_{digest}.json"

    def _load_chunk_cache(self, path: Path, expected_meta: dict[str, Any]) -> dict[int, str] | None:
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("root is not object")
            if payload.get("meta") != expected_meta:
                raise ValueError("meta mismatch")
            raw = payload.get("translations")
            if not isinstance(raw, dict):
                raise ValueError("translations is not object")
            translations: dict[int, str] = {}
            for key, value in raw.items():
                index = int(key)
                text = str(value or "").strip()
                if text:
                    translations[index] = text
            expected_indices = {
                int(item["index"])
                for item in expected_meta.get("segments", [])
                if isinstance(item, dict) and "index" in item
            }
            if not expected_indices.issubset(translations):
                raise ValueError("missing translated indices")
        except Exception as exc:
            logger.info("AI translation chunk cache invalid: %s reason=%s", path, exc)
            return None
        return translations

    def _write_chunk_cache(self, path: Path, meta: dict[str, Any], translations: dict[int, str]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "meta": meta,
            "translations": {str(index): text for index, text in sorted(translations.items())},
        }
        tmp_path = path.with_suffix(path.suffix + ".tmp")
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp_path.replace(path)

    def _require_api_key(self) -> None:
        if not self.api_key:
            raise ProviderError("ChÆa nhập KRouter API Key")


class MockTranslationService(TranslationService):
    """Provider giả lập ổn đá‹nh đề chạy MVP và kiềm thử offline."""

    batch_size = 100

    def detect_language(self, text: str) -> str:
        return detect_basic_language(text)

    def translate_text(self, text: str, target_language: str, source_language: str | None = None) -> str:
        if not text.strip():
            return ""
        source = source_language or self.detect_language(text)
        source = normalize_language_code(source, default="auto")
        target_language = normalize_language_code(target_language, default="vi")
        if source == target_language:
            return text
        return f"[giả lập {target_language}] {text}"


def make_translation_service(
    name: str | None,
    ai_config: AiTranslationConfig | None = None,
) -> TranslationService:
    if name in {"krouter", "ai", "krouter-ai", "mmostore", "groq", "groq-ai"}:
        return KRouterAiTranslationService(ai_config or AiTranslationConfig())
    if name == "mock":
        return MockTranslationService()
    return GoogleHttpTranslationService()
