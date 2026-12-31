from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections.abc import Callable, Iterable
from enum import StrEnum
from pathlib import Path
from typing import Any

from app.core.config import TEMP_DIR, AppConfig
from app.core.subtitle import SubtitleDocument, SubtitleLine
from app.core.translation_system import resolve_translation_engine
from app.core.vietnamese_subtitle_rewriter import rewrite_vietnamese_subtitle_text
from app.providers.ai_base import AiProviderBase, AiRequest
from app.providers.argos_translation import ArgosTranslationProvider
from app.providers.custom_ai_provider import CustomAiProvider
from app.providers.custom_translation import CustomTranslationProvider
from app.providers.gemini_translation import GeminiTranslationProvider
from app.providers.google_web_translation import GoogleWebTranslationProvider
from app.providers.libretranslate_translation import LibreTranslateProvider
from app.providers.local_provider import LocalMockProvider
from app.providers.madlad_provider import MadladTranslationProvider
from app.providers.nllb_ct2_translation import NllbCt2TranslationProvider
from app.providers.openai_compatible_translation import (
    NINEROUTER_AUTO_MODEL,
    NINEROUTER_DEFAULT_BASE_URL,
    NINEROUTER_LOCAL_DEFAULT_BASE_URL,
    NINEROUTER_LOCAL_DEFAULT_MODEL,
    WIRE_RESPONSES,
    OpenAICompatibleTranslationProvider,
)
from app.providers.openai_translation import OpenAiTranslationProvider
from app.providers.opus_mt_provider import (
    LocalAutoViTranslationProvider,
    OpusMtEnViTranslationProvider,
    OpusMtToViTranslationProvider,
)
from app.providers.translation_base import (
    AiClientTranslationProvider,
    CHINESE_GAME_TRANSLATION_GUIDANCE,
    TranslationProgress,
    TranslationProvider,
    detect_language_from_text,
    lines_per_minute,
    looks_romanized_cjk_text,
    normalize_language_code,
    smooth_vietnamese_texts,
    stabilize_vietnamese_subtitle_pronouns,
)


class RewriteMode(StrEnum):
    LITERAL = "Dich sat nghia"
    NATURAL = "Dich tu nhien"
    MOVIE_REVIEW = "Viet lai kieu review phim"
    ANIME_RECAP = "Viet lai kieu recap anime"
    SHORTS_STORY = "Ke chuyen YouTube Shorts"
    EDUCATION = "Giao duc/lich su"
    PSYCHOLOGY = "Tam ly hoc"
    SPACE = "Vu tru/khoa hoc"
    SURVIVAL = "Tham hoa/sinh ton"
    RANKING = "Ranking/xep hang"
    NO_DIALOGUE = "Video khong thoai"

class CustomAiTranslationProvider(AiClientTranslationProvider):
    name = "custom_ai"
    chunk_progress_message = "custom ai chunk"

    def __init__(
        self,
        endpoint: str,
        api_key: str = "",
        *,
        enable_cache: bool = True,
        smooth_vietnamese: bool = True,
    ):
        self.endpoint = (endpoint or "").strip()
        self.api_key = api_key
        super().__init__(
            CustomAiProvider(self.endpoint, api_key),
            enable_cache=enable_cache,
            smooth_vietnamese=smooth_vietnamese,
        )

    def validate_config(self) -> bool:
        return bool(self.endpoint)


def _postprocess_vietnamese_document(document: SubtitleDocument, target_language: str) -> SubtitleDocument:
    if normalize_language_code(target_language) != "vi":
        return document
    source_texts = [line.text for line in document.lines]
    translated_texts = stabilize_vietnamese_subtitle_pronouns(
        source_texts,
        [line.translation for line in document.lines],
    )
    translated_texts = [
        _rewrite_vietnamese_translation_contextual(source, translation)
        for source, translation in zip(source_texts, translated_texts, strict=False)
    ]
    lines = [
        SubtitleLine(line.index, line.start_ms, line.end_ms, line.text, translation)
        for line, translation in zip(document.lines, translated_texts, strict=False)
    ]
    return SubtitleDocument(lines, language=document.language)


def _rewrite_vietnamese_translation_contextual(source: str, translation: str) -> str:
    updated = rewrite_vietnamese_subtitle_text(translation, source_text=source)
    if updated.casefold() == str(translation or "").casefold():
        return translation
    return updated


class SubtitleTranslator:
    def __init__(
        self,
        provider: AiProviderBase | TranslationProvider | None = None,
        chunk_size: int = 35,
        *,
        resume_enabled: bool = False,
        resume_path: str | Path | None = None,
        max_retries: int = 2,
    ):
        self.provider = provider or LocalMockProvider()
        self.chunk_size = max(1, chunk_size)
        self.resume_enabled = resume_enabled
        self.resume_path = Path(resume_path) if resume_path else None
        self.max_retries = max(1, int(max_retries or 1))

    def translate(
        self,
        document: SubtitleDocument,
        *,
        target_language: str = "Vietnamese",
        source_language: str = "",
        mode: RewriteMode = RewriteMode.NATURAL,
        length_policy: str = "Giu nguyen do dai",
        on_progress: Callable[[int, int], None] | None = None,
        on_log: Callable[[str], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
        wait_if_paused: Callable[[], None] | None = None,
    ) -> SubtitleDocument:
        """Translate or rewrite subtitles while preserving indexes and timestamps."""
        if not document.lines:
            return SubtitleDocument(language=target_language)
        document_translator = getattr(self.provider, "translate_document", None)
        if callable(document_translator) and bool(getattr(self.provider, "force_full_document_translation", False)):
            translated_document = document_translator(
                document,
                target_language=target_language,
                source_language=source_language or document.language or "auto",
                on_progress=on_progress,
                on_log=on_log,
                should_cancel=should_cancel,
                wait_if_paused=wait_if_paused,
                chunk_size=self.chunk_size,
                mode=mode,
                length_policy=length_policy,
            )
            return _postprocess_vietnamese_document(translated_document, target_language)

        resume_file = self.resume_path or _default_resume_path(
            self.provider,
            document,
            target_language,
            source_language,
            mode,
            length_policy,
        )
        translations = _load_resume_translations(resume_file) if self.resume_enabled else {}
        chunks = list(_chunks(document.lines, self.chunk_size))
        total_chunks = len(chunks)
        started = time.monotonic()

        for chunk_number, chunk in enumerate(chunks, start=1):
            if wait_if_paused:
                wait_if_paused()
            if should_cancel and should_cancel():
                raise RuntimeError("Da dung dich theo yeu cau.")
            missing_lines = [line for line in chunk if line.index not in translations]
            if not missing_lines:
                if on_log:
                    on_log(f"bo qua chunk {chunk_number}/{total_chunks} da co trong resume")
                if on_progress:
                    on_progress(chunk_number, total_chunks)
                continue

            payload = _payload_with_context(document.lines, missing_lines, radius=4)
            if on_log:
                start_index = payload[0]["index"]
                end_index = payload[-1]["index"]
                on_log(f"dich chunk {chunk_number}/{total_chunks}, dong {start_index}-{end_index}")

            for attempt in range(1, self.max_retries + 1):
                try:
                    translations.update(
                        _translate_payload(
                            self.provider,
                            payload,
                            target_language=target_language,
                            source_language=source_language or document.language or "auto",
                            mode=mode,
                            length_policy=length_policy,
                            chunk_size=len(payload),
                        )
                    )
                    break
                except Exception as exc:
                    if attempt >= self.max_retries:
                        if len(payload) <= 1:
                            if self.resume_enabled:
                                _save_resume_translations(resume_file, translations)
                            raise
                        if on_log:
                            on_log(f"chunk {chunk_number}/{total_chunks} loi: {exc}; fallback tung dong")
                        for item in payload:
                            if wait_if_paused:
                                wait_if_paused()
                            if should_cancel and should_cancel():
                                if self.resume_enabled:
                                    _save_resume_translations(resume_file, translations)
                                raise RuntimeError("Da dung dich theo yeu cau.") from exc
                            try:
                                translations.update(
                                    _translate_payload(
                                        self.provider,
                                        [item],
                                        target_language=target_language,
                                        source_language=source_language or document.language or "auto",
                                        mode=mode,
                                        length_policy=length_policy,
                                        chunk_size=1,
                                    )
                                )
                            except Exception:
                                if self.resume_enabled:
                                    _save_resume_translations(resume_file, translations)
                                raise
                            if self.resume_enabled:
                                _save_resume_translations(resume_file, translations)
                        break
                    delay = _retry_backoff_seconds(attempt - 1)
                    if on_log:
                        on_log(f"chunk {chunk_number}/{total_chunks} loi lan {attempt}: {exc}; retry sau {delay:.1f}s")
                    time.sleep(delay)
                    if wait_if_paused:
                        wait_if_paused()
                    if should_cancel and should_cancel():
                        raise RuntimeError("Da dung dich theo yeu cau.") from exc

            if self.resume_enabled:
                _save_resume_translations(resume_file, translations)
            done_lines = sum(1 for line in document.lines if line.index in translations)
            speed = lines_per_minute(done_lines, started)
            if on_log:
                on_log(f"da dich {done_lines}/{len(document.lines)} dong, toc do {speed:.1f} dong/phut")
            if on_progress:
                _emit_subtitle_progress(
                    on_progress,
                    TranslationProgress(
                        engine=getattr(self.provider, "name", self.provider.__class__.__name__),
                        done=done_lines,
                        total=len(document.lines),
                        chunk=chunk_number,
                        total_chunks=total_chunks,
                        lines_per_minute=speed,
                        message=f"chunk {chunk_number}/{total_chunks}",
                    ),
                    fallback_done=chunk_number,
                    fallback_total=total_chunks,
                )

        source_texts = [line.text for line in document.lines]
        translated_texts = [translations.get(line.index, line.text) for line in document.lines]
        if normalize_language_code(target_language) == "vi":
            translated_texts = stabilize_vietnamese_subtitle_pronouns(source_texts, translated_texts)
            translated_texts = [
                _rewrite_vietnamese_translation_contextual(source, translation)
                for source, translation in zip(source_texts, translated_texts, strict=False)
            ]
        lines = [
            SubtitleLine(line.index, line.start_ms, line.end_ms, line.text, translation)
            for line, translation in zip(document.lines, translated_texts, strict=False)
        ]
        return SubtitleDocument(lines, language=target_language)


class TranslationEngineManager(TranslationProvider):
    name = "auto"

    def __init__(self, config: AppConfig, engine: str = "auto"):
        self.config = config
        self.requested_engine = (engine or config.translation_default_engine or "auto").strip().lower() or "auto"
        self.engine = resolve_translation_engine(config, self.requested_engine)
        self.name = self.engine
        self.cache_identity = f"translation_manager:{self.engine}:api_contextual_natural_v3"
        self.last_provider_name = ""
        self._provider_cache: dict[str, TranslationProvider] = {}
        self._runtime_on_log: Callable[[str], None] | None = None

    @property
    def force_full_document_translation(self) -> bool:
        try:
            provider = self._select_provider()
        except Exception:
            return False
        return bool(getattr(provider, "force_full_document_translation", False))

    def validate_config(self) -> bool:
        try:
            self._select_provider()
        except Exception:
            return False
        return True

    def supported_languages(self) -> list[str]:
        return ["auto", "ar", "de", "en", "es", "fr", "id", "ja", "ko", "ru", "th", "vi", "zh"]

    def translate_texts(
        self,
        texts: list[str],
        source_lang: str,
        target_lang: str,
        progress_callback: Callable[..., None] | None = None,
    ) -> list[str]:
        errors: list[str] = []
        for provider in self._ready_providers():
            self.last_provider_name = provider.name
            self._bind_provider_runtime_callbacks(provider)
            try:
                translated = provider.translate_texts(
                    texts, source_lang, target_lang, progress_callback=progress_callback
                )
                return self._smooth_texts_if_needed(translated, target_lang)
            except Exception as exc:
                errors.append(f"{provider.name}: {exc}")
        raise RuntimeError(f"Khong co translation engine dich duoc. Chi tiet: {' | '.join(errors)}")

    def translate_srt_items(
        self,
        items: list[dict[str, Any]],
        source_lang: str,
        target_lang: str,
        chunk_size: int = 30,
        progress_callback: Callable[..., None] | None = None,
    ) -> list[dict[str, Any]]:
        if self.engine == "hybrid_review":
            rough_provider = self._select_provider(preferred_engine="nllb_ct2")
            translated = rough_provider.translate_srt_items(
                items, source_lang, target_lang, chunk_size, progress_callback
            )
            texts = [str(item.get("translation") or item.get("text") or "") for item in translated]
            if self.config.secrets.gemini_api_key:
                reviewer = GeminiTranslationProvider(
                    self.config.secrets.gemini_api_key,
                    enable_cache=self.config.enable_translation_cache,
                    smooth_vietnamese=True,
                )
                self.last_provider_name = f"{rough_provider.name}+gemini_review"
                return reviewer.translate_srt_items(
                    [{**item, "text": text} for item, text in zip(translated, texts, strict=False)],
                    target_lang,
                    target_lang,
                    chunk_size,
                    progress_callback,
                )
            if self.config.secrets.openai_api_key:
                reviewer = OpenAiTranslationProvider(
                    self.config.secrets.openai_api_key,
                    enable_cache=self.config.enable_translation_cache,
                    smooth_vietnamese=True,
                )
                self.last_provider_name = f"{rough_provider.name}+openai_review"
                return reviewer.translate_srt_items(
                    [{**item, "text": text} for item, text in zip(translated, texts, strict=False)],
                    target_lang,
                    target_lang,
                    chunk_size,
                    progress_callback,
                )
            if not self.config.enable_vietnamese_smoothing:
                self.last_provider_name = rough_provider.name
                return translated
            self.last_provider_name = f"{rough_provider.name}+local_smooth"
            smoothed = smooth_vietnamese_texts(texts)
            output: list[dict[str, Any]] = []
            for item, text in zip(translated, smoothed, strict=False):
                updated = dict(item)
                updated["translation"] = text
                output.append(updated)
            return output

        errors: list[str] = []
        for provider in self._ready_providers():
            self.last_provider_name = provider.name
            self._bind_provider_runtime_callbacks(provider)
            try:
                translated = provider.translate_srt_items(
                    items, source_lang, target_lang, chunk_size, progress_callback
                )
                self.last_provider_name = getattr(provider, "last_provider_name", provider.name)
                return self._smooth_items_if_needed(translated, target_lang)
            except Exception as exc:
                errors.append(f"{provider.name}: {exc}")
        raise RuntimeError(f"Khong co translation engine dich duoc. Chi tiet: {' | '.join(errors)}")

    def translate_document(
        self,
        document: SubtitleDocument,
        *,
        target_language: str,
        source_language: str,
        on_progress: Callable[..., None] | None = None,
        on_log: Callable[[str], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
        wait_if_paused: Callable[[], None] | None = None,
        chunk_size: int | None = None,
        mode: RewriteMode | str | None = None,
        length_policy: str = "",
    ) -> SubtitleDocument:
        errors: list[str] = []
        for provider in self._ready_providers():
            self.last_provider_name = provider.name
            self._bind_provider_runtime_callbacks(provider, on_log=on_log)
            document_translator = getattr(provider, "translate_document", None)
            try:
                if callable(document_translator):
                    translated_document = document_translator(
                        document,
                        target_language=target_language,
                        source_language=source_language,
                        on_progress=on_progress,
                        on_log=on_log,
                        should_cancel=should_cancel,
                        wait_if_paused=wait_if_paused,
                        chunk_size=chunk_size,
                        mode=mode,
                        length_policy=length_policy,
                    )
                else:
                    items = [
                        {
                            "index": line.index,
                            "start_ms": line.start_ms,
                            "end_ms": line.end_ms,
                            "text": line.text,
                        }
                        for line in document.lines
                    ]
                    translated_items = provider.translate_srt_items(
                        items,
                        source_language,
                        target_language,
                        chunk_size=chunk_size or max(1, len(items)),
                        progress_callback=on_progress,
                    )
                    translated_document = SubtitleDocument(
                        [
                            SubtitleLine(
                                index=int(item.get("index") or line.index),
                                start_ms=int(item.get("start_ms") or line.start_ms),
                                end_ms=int(item.get("end_ms") or line.end_ms),
                                text=line.text,
                                translation=str(item.get("translation") or ""),
                            )
                            for line, item in zip(document.lines, translated_items, strict=False)
                        ],
                        language=target_language,
                    )
                self.last_provider_name = getattr(provider, "last_provider_name", provider.name)
                translated_document.lines = [
                    SubtitleLine(line.index, line.start_ms, line.end_ms, line.text, line.translation)
                    for line in translated_document.lines
                ]
                if normalize_language_code(target_language) == "vi":
                    translated_document.lines = [
                        SubtitleLine(
                            line.index,
                            line.start_ms,
                            line.end_ms,
                            line.text,
                            translation,
                        )
                        for line, translation in zip(
                            translated_document.lines,
                            stabilize_vietnamese_subtitle_pronouns(
                                [line.text for line in translated_document.lines],
                                [line.translation for line in translated_document.lines],
                            ),
                            strict=False,
                        )
                    ]
                translated_document = _postprocess_vietnamese_document(translated_document, target_language)
                return translated_document
            except Exception as exc:
                errors.append(f"{provider.name}: {exc}")
        raise RuntimeError(f"Khong co translation engine dich duoc. Chi tiet: {' | '.join(errors)}")

    def bind_runtime_callbacks(self, *, on_log: Callable[[str], None] | None = None) -> None:
        self._runtime_on_log = on_log
        for provider in self._provider_cache.values():
            self._bind_provider_runtime_callbacks(provider, on_log=on_log)

    def _select_provider(self, preferred_engine: str | None = None) -> TranslationProvider:
        for provider in self._ready_providers(preferred_engine):
            return provider
        raise RuntimeError(
            "Khong co translation engine kha dung. "
            "Hay cai MADLAD/OPUS dependencies, download NLLB model, cai Argos package, "
            "chay LibreTranslate local, hoac nhap Gemini/OpenAI key."
        )

    def _ready_providers(self, preferred_engine: str | None = None) -> list[TranslationProvider]:
        errors: list[str] = []
        ready: list[TranslationProvider] = []
        for provider in self._candidate_providers(preferred_engine or self.engine):
            try:
                if provider.validate_config():
                    ready.append(provider)
                    continue
                errors.append(f"{provider.name}: config chua san sang")
            except Exception as exc:
                errors.append(f"{provider.name}: {exc}")
        if ready:
            return ready
        raise RuntimeError(
            "Khong co translation engine kha dung. "
            "Hay cai MADLAD/OPUS dependencies, download NLLB model, cai Argos package, "
            "chay LibreTranslate local, hoac nhap Gemini/OpenAI key. "
            f"Chi tiet: {' | '.join(errors)}"
        )

    def _candidate_providers(self, engine: str) -> list[TranslationProvider]:
        value = (engine or "auto").strip().lower()
        if value in {"auto", "default", "translation_manager"}:
            api_providers = self._quality_api_providers()
            return api_providers
        if value in {"high_quality_api", "api", "ai"}:
            return self._quality_api_providers()
        if value == "groq":
            return [self._openai_compatible()]
        if value in {"ninerouter", "nine_router", "9router"}:
            return [self._ninerouter()]
        if value in {"ninerouter_local", "nine_router_local", "9router_local", "local_ninerouter"}:
            return [self._ninerouter_local()]
        if value in {"openai_compatible", "krouter"}:
            return [self._openai_compatible()]
        if value == "gemini":
            if self.config.secrets.gemini_api_key:
                return [self._gemini()]
            return []
        if value == "openai":
            if self.config.secrets.openai_api_key:
                return [self._openai()]
            return []
        if value in {"custom_ai", "settings_custom_ai"}:
            return [self._custom_ai()]
        if value in {"fast_offline", "fast", "offline_fast"}:
            return []
        if value in {"balanced_offline", "balanced", "nllb", "nllb_ct2"}:
            return []
        if value == "hybrid_review":
            return []
        if value in {"google", "google_web", "google_translate"}:
            return [self._google()]
        if value in {"commercial_local", "commercial_vi", "madlad_opus", "madlad-opus"}:
            return [self._madlad(), self._local_auto_vi()]
        if value in {"madlad", "madlad400", "madlad-400", "madlad400_mt", "madlad400-mt"}:
            return [self._madlad(), self._local_auto_vi()]
        if value in {"local_auto_vi", "auto_local_vi", "auto-local-vi"}:
            return [self._local_auto_vi()]
        if value in {"opus", "opus_mt", "opus-mt", "opus_to_vi", "opus-to-vi"}:
            return [self._opus_to_vi()]
        if value in {"opus_en_vi", "opus-en-vi", "opus-mt-en-vi"}:
            return [self._opus_en_vi(), self._local_auto_vi()]
        if value == "argos":
            return [self._argos()]
        if value == "libretranslate":
            return [self._libre()]
        if value == "custom":
            return [self._custom()]
        return self._quality_api_providers()

    def _quality_api_providers(self) -> list[TranslationProvider]:
        providers: list[TranslationProvider] = []
        if self.config.secrets.groq_api_key.strip() or (
            "groq.com" in (self.config.openai_compatible_base_url or "").lower() and self._openai_compatible_api_key()
        ):
            providers.append(self._openai_compatible())
        if self.config.secrets.gemini_api_key:
            providers.append(self._gemini())
        if self.config.secrets.openai_api_key:
            providers.append(self._openai())
        if self._ninerouter_api_key_for_auto():
            providers.append(self._ninerouter())
        if (
            self._openai_compatible_api_key()
            and self._openai_compatible_api_key() != self.config.secrets.groq_api_key.strip()
        ):
            provider = self._openai_compatible()
            if provider not in providers:
                providers.append(provider)
        return providers

    def _google(self) -> TranslationProvider:
        return self._provider_cache.setdefault(
            "google_web",
            GoogleWebTranslationProvider(enable_cache=self.config.enable_translation_cache),
        )

    def _nllb(self) -> TranslationProvider:
        return self._provider_cache.setdefault(
            "nllb_ct2",
            NllbCt2TranslationProvider(
                self.config.nllb_ct2_model_path,
                device=self.config.translation_device,
                quantization=self.config.translation_quantization,
                enable_cache=self.config.enable_translation_cache,
            ),
        )

    def _madlad(self) -> TranslationProvider:
        return self._provider_cache.setdefault(
            "madlad400",
            MadladTranslationProvider(device=self.config.translation_device),
        )

    def _local_auto_vi(self) -> TranslationProvider:
        return self._provider_cache.setdefault(
            "local_auto_vi",
            LocalAutoViTranslationProvider(),
        )

    def _opus_to_vi(self) -> TranslationProvider:
        return self._provider_cache.setdefault(
            "opus_to_vi",
            OpusMtToViTranslationProvider(device=self.config.translation_device),
        )

    def _opus_en_vi(self) -> TranslationProvider:
        return self._provider_cache.setdefault(
            "opus_en_vi",
            OpusMtEnViTranslationProvider(device=self.config.translation_device),
        )

    def _argos(self) -> TranslationProvider:
        return self._provider_cache.setdefault(
            "argos",
            ArgosTranslationProvider(enable_cache=self.config.enable_translation_cache),
        )

    def _libre(self) -> TranslationProvider:
        return self._provider_cache.setdefault(
            "libretranslate",
            LibreTranslateProvider(self.config.libretranslate_url, enable_cache=self.config.enable_translation_cache),
        )

    def _gemini(self) -> TranslationProvider:
        return self._provider_cache.setdefault(
            "gemini",
            GeminiTranslationProvider(
                self.config.secrets.gemini_api_key,
                enable_cache=self.config.enable_translation_cache,
                smooth_vietnamese=self.config.enable_vietnamese_smoothing,
            ),
        )

    def _openai(self) -> TranslationProvider:
        return self._provider_cache.setdefault(
            "openai",
            OpenAiTranslationProvider(
                self.config.secrets.openai_api_key,
                enable_cache=self.config.enable_translation_cache,
                smooth_vietnamese=self.config.enable_vietnamese_smoothing,
            ),
        )

    def _custom_ai(self) -> TranslationProvider:
        return self._provider_cache.setdefault(
            "custom_ai",
            CustomAiTranslationProvider(
                self.config.custom_ai_endpoint,
                self.config.secrets.custom_ai_api_key,
                enable_cache=self.config.enable_translation_cache,
                smooth_vietnamese=self.config.enable_vietnamese_smoothing,
            ),
        )

    def _openai_compatible(self) -> TranslationProvider:
        return self._provider_cache.setdefault(
            "openai_compatible",
            OpenAICompatibleTranslationProvider(
                self._openai_compatible_api_key(),
                self.config.openai_compatible_base_url,
                self.config.openai_compatible_model,
                enable_cache=self.config.enable_translation_cache,
                smooth_vietnamese=self.config.enable_vietnamese_smoothing,
                translation_mode=str(getattr(self.config, "groq_translation_mode", "auto") or "auto"),
                batch_size=int(
                    getattr(
                        self.config, "groq_translation_batch_size", getattr(self.config, "translation_chunk_size", 50)
                    )
                    or 50
                ),
                batch_overlap=int(getattr(self.config, "groq_translation_batch_overlap", 5) or 5),
                min_batch_size=int(getattr(self.config, "groq_translation_min_batch_size", 10) or 10),
                max_retry_per_batch=int(getattr(self.config, "groq_translation_max_retry_per_batch", 5) or 5),
                max_concurrency=int(getattr(self.config, "groq_translation_max_concurrency", 1) or 1),
                use_context_translation=bool(getattr(self.config, "groq_translation_use_context", True)),
                use_translation_cache=bool(
                    getattr(self.config, "groq_translation_use_cache", self.config.enable_translation_cache)
                ),
                auto_model_fallback=bool(getattr(self.config, "groq_translation_auto_model_fallback", True)),
                auto_repair_batches=bool(getattr(self.config, "groq_translation_auto_repair", True)),
            ),
        )

    def _ninerouter(self) -> TranslationProvider:
        return self._provider_cache.setdefault(
            "ninerouter",
            OpenAICompatibleTranslationProvider(
                self._ninerouter_api_key(allow_shared=True),
                NINEROUTER_DEFAULT_BASE_URL,
                NINEROUTER_AUTO_MODEL,
                enable_cache=self.config.enable_translation_cache,
                smooth_vietnamese=self.config.enable_vietnamese_smoothing,
                translation_mode=str(getattr(self.config, "groq_translation_mode", "auto") or "auto"),
                batch_size=int(
                    getattr(
                        self.config, "groq_translation_batch_size", getattr(self.config, "translation_chunk_size", 50)
                    )
                    or 50
                ),
                batch_overlap=int(getattr(self.config, "groq_translation_batch_overlap", 5) or 5),
                min_batch_size=int(getattr(self.config, "groq_translation_min_batch_size", 10) or 10),
                max_retry_per_batch=int(getattr(self.config, "groq_translation_max_retry_per_batch", 5) or 5),
                max_concurrency=int(getattr(self.config, "groq_translation_max_concurrency", 1) or 1),
                use_context_translation=bool(getattr(self.config, "groq_translation_use_context", True)),
                use_translation_cache=bool(
                    getattr(self.config, "groq_translation_use_cache", self.config.enable_translation_cache)
                ),
                auto_model_fallback=bool(getattr(self.config, "groq_translation_auto_model_fallback", True)),
                auto_repair_batches=bool(getattr(self.config, "groq_translation_auto_repair", True)),
                wire_api=WIRE_RESPONSES,
            ),
        )

    def _ninerouter_local(self) -> TranslationProvider:
        base_url = str(getattr(self.config, "ninerouter_local_base_url", "") or NINEROUTER_LOCAL_DEFAULT_BASE_URL)
        model = str(getattr(self.config, "ninerouter_local_model", "") or NINEROUTER_LOCAL_DEFAULT_MODEL)
        return self._provider_cache.setdefault(
            "ninerouter_local",
            OpenAICompatibleTranslationProvider(
                self._ninerouter_api_key(allow_shared=True),
                base_url,
                model,
                enable_cache=self.config.enable_translation_cache,
                smooth_vietnamese=self.config.enable_vietnamese_smoothing,
                translation_mode=str(getattr(self.config, "groq_translation_mode", "auto") or "auto"),
                batch_size=int(
                    getattr(
                        self.config, "groq_translation_batch_size", getattr(self.config, "translation_chunk_size", 50)
                    )
                    or 50
                ),
                batch_overlap=int(getattr(self.config, "groq_translation_batch_overlap", 5) or 5),
                min_batch_size=int(getattr(self.config, "groq_translation_min_batch_size", 10) or 10),
                max_retry_per_batch=int(getattr(self.config, "groq_translation_max_retry_per_batch", 5) or 5),
                max_concurrency=int(getattr(self.config, "groq_translation_max_concurrency", 1) or 1),
                use_context_translation=bool(getattr(self.config, "groq_translation_use_context", True)),
                use_translation_cache=bool(
                    getattr(self.config, "groq_translation_use_cache", self.config.enable_translation_cache)
                ),
                auto_model_fallback=False,
                auto_repair_batches=bool(getattr(self.config, "groq_translation_auto_repair", True)),
                wire_api=WIRE_RESPONSES,
            ),
        )

    def _custom(self) -> TranslationProvider:
        return self._provider_cache.setdefault(
            "custom",
            CustomTranslationProvider(
                self.config.custom_translation_endpoint,
                self.config.secrets.custom_translation_api_key,
                enable_cache=self.config.enable_translation_cache,
            ),
        )

    def _openai_compatible_api_key(self) -> str:
        if "groq.com" in (self.config.openai_compatible_base_url or "").lower():
            groq_key = self.config.secrets.groq_api_key.strip() or os.getenv("GROQ_API_KEY", "").strip()
            shared_key = self.config.secrets.openai_compatible_api_key.strip()
            if shared_key.startswith("gsk_"):
                return groq_key or shared_key
            return groq_key
        return self.config.secrets.openai_compatible_api_key.strip()

    def _ninerouter_api_key(self, *, allow_shared: bool = False) -> str:
        key = os.getenv("NINEROUTER_API_KEY", "").strip() or os.getenv("KROUTER_API_KEY", "").strip()
        if key:
            return key
        shared_key = self.config.secrets.openai_compatible_api_key.strip()
        if not shared_key:
            return ""
        if allow_shared:
            return shared_key
        base_url = (self.config.openai_compatible_base_url or "").lower()
        return shared_key if "trannhatcse.tokyo" in base_url else ""

    def _ninerouter_api_key_for_auto(self) -> str:
        env_key = os.getenv("NINEROUTER_API_KEY", "").strip() or os.getenv("KROUTER_API_KEY", "").strip()
        if env_key:
            return env_key
        shared_key = self.config.secrets.openai_compatible_api_key.strip()
        if not shared_key:
            return ""
        base_url = (self.config.openai_compatible_base_url or "").strip().lower()
        if not base_url or "groq.com" in base_url or "trannhatcse.tokyo" in base_url:
            return shared_key
        return ""

    def _smooth_texts_if_needed(self, texts: list[str], target_lang: str) -> list[str]:
        if not self.config.enable_vietnamese_smoothing or normalize_language_code(target_lang) != "vi":
            return texts
        return smooth_vietnamese_texts(texts)

    def _smooth_items_if_needed(self, items: list[dict[str, Any]], target_lang: str) -> list[dict[str, Any]]:
        if not self.config.enable_vietnamese_smoothing or normalize_language_code(target_lang) != "vi":
            return items
        smoothed = smooth_vietnamese_texts([str(item.get("translation") or "") for item in items])
        output: list[dict[str, Any]] = []
        for item, text in zip(items, smoothed, strict=False):
            updated = dict(item)
            updated["translation"] = text
            output.append(updated)
        return output

    def _bind_provider_runtime_callbacks(
        self,
        provider: TranslationProvider,
        *,
        on_log: Callable[[str], None] | None = None,
    ) -> None:
        callback = on_log or self._runtime_on_log
        binder = getattr(provider, "bind_runtime_callbacks", None)
        if callable(binder):
            binder(on_log=callback)


def infer_source_language_for_translation(
    document: SubtitleDocument,
    target_language: str,
    configured_source: str = "",
) -> str:
    """Avoid reusing the target language as source after a translated document is reloaded."""
    target_code = normalize_language_code(target_language)
    configured_code = normalize_language_code(configured_source)
    sample = " ".join(line.text for line in document.lines[:12] if line.text.strip())
    detected = detect_language_from_text(sample) if sample else "auto"
    has_existing_translations = any(line.translation.strip() for line in document.lines)

    if configured_code and configured_code != "auto":
        if configured_code != target_code:
            if _source_choice_conflicts_with_sample(configured_code, detected, sample):
                return detected
            return configured_source
        if has_existing_translations and detected and detected != target_code:
            return detected
        return "auto"

    document_code = normalize_language_code(document.language)
    if document_code and document_code != "auto" and document_code != target_code:
        if _source_choice_conflicts_with_sample(document_code, detected, sample):
            return detected
        return document.language
    if has_existing_translations and detected and detected != target_code:
        return detected
    if document_code and document_code == target_code and not has_existing_translations:
        return document.language
    return detected or "auto"


def _source_choice_conflicts_with_sample(configured_code: str, detected_code: str, sample: str) -> bool:
    if not sample or not detected_code or detected_code == "auto" or configured_code == detected_code:
        return False
    if configured_code == "zh" and looks_romanized_cjk_text(sample):
        return False
    if detected_code == "zh" and configured_code != "zh" and looks_romanized_cjk_text(sample):
        return True
    configured_script = _language_script_group(configured_code)
    detected_script = _language_script_group(detected_code)
    if configured_script == detected_script == "latin":
        return False
    if configured_script != "latin" and detected_script == "latin" and re.search(r"[A-Za-z]", sample):
        return True
    return bool(configured_script != detected_script and _has_script_signal(sample, detected_script))


def _language_script_group(language_code: str) -> str:
    code = normalize_language_code(language_code)
    if code in {"zh", "ja"}:
        return "cjk"
    if code == "ko":
        return "hangul"
    if code == "th":
        return "thai"
    if code == "ar":
        return "arabic"
    if code == "ru":
        return "cyrillic"
    return "latin"


def _has_script_signal(text: str, script: str) -> bool:
    patterns = {
        "cjk": r"[\u3040-\u30ff\u4e00-\u9fff]",
        "hangul": r"[\uac00-\ud7af]",
        "thai": r"[\u0e00-\u0e7f]",
        "arabic": r"[\u0600-\u06ff]",
        "cyrillic": r"[\u0400-\u04ff]",
        "latin": r"[A-Za-z\u00c0-\u00ff\u0102\u0103\u0110\u0111\u0128\u0129\u0168\u0169\u01A0\u01A1\u01AF\u01B0\u1EA0-\u1EF9]",
    }
    return bool(re.search(patterns.get(script, r""), text or ""))


def _translate_payload(
    provider: AiProviderBase | TranslationProvider,
    payload: list[dict[str, Any]],
    *,
    target_language: str,
    source_language: str,
    mode: RewriteMode,
    length_policy: str,
    chunk_size: int,
) -> dict[int, str]:
    srt_translator = getattr(provider, "translate_srt_items", None)
    if callable(srt_translator):
        translated_payload = _payload_with_translation_style(provider, payload, mode, length_policy)
        translated_items = srt_translator(translated_payload, source_language, target_language, chunk_size=chunk_size)
        return _items_to_translation_map(translated_items)

    segment_translator = getattr(provider, "translate_segments", None)
    if callable(segment_translator):
        return segment_translator(
            payload,
            target_language=target_language,
            source_language=source_language,
            mode=mode,
            length_policy=length_policy,
        )

    video_context = ""
    for item in payload:
        if isinstance(item, dict) and str(item.get("video_context") or "").strip():
            video_context = str(item.get("video_context") or "").strip()
            break
    context_block = f"Full video context for meaning only:\n{video_context}\n" if video_context else ""
    prompt = (
        "Translate or rewrite these subtitle lines for voice-over.\n"
        "Return valid JSON only, no markdown, no explanation.\n"
        'JSON schema: {"segments":[{"index":1,"translation":"..."}]}\n'
        "Keep every index unchanged. Do not merge, remove, reorder or duplicate lines.\n"
        f"Source language: {source_language or 'auto'}\n"
        f"Target language: {target_language}\nMode: {mode.value}\nLength policy: {length_policy}\n"
        "Translate from the source language to the target language; do not translate in the reverse direction.\n"
        "If mode is literal translation, preserve the exact meaning, names, numbers, speaker intent and order of facts. "
        "Do not summarize, add commentary, change tone, or invent details.\n"
        "If mode is rewrite, keep the same facts and timing while making the wording natural.\n"
        "Every translation must be in the target language. Do not copy the source text unless it is a proper noun, number, brand, or untranslatable term.\n"
        "For Vietnamese target, output Vietnamese written in Latin script. Translate Chinese, Japanese, and Korean text; "
        "do not leave CJK characters in the translation. Romanize proper names if needed.\n"
        "For Vietnamese target, keep character references consistent across every segment. If the same person is a boy/girl/man/woman, "
        "use one natural form such as 'cậu bé', 'cô bé', 'người đàn ông', or 'người phụ nữ'; do not randomly switch between 'ông', 'anh ta', 'anh ấy', 'nó', and the character noun.\n"
        "If source text is Mandarin pinyin/romanized Chinese, infer the spoken Chinese meaning and translate it; "
        "do not leave pinyin phrases in the target language except clear proper names.\n"
        f"{CHINESE_GAME_TRANSLATION_GUIDANCE}\n"
        f"{context_block}"
        "Use context_before and context_after to resolve pronouns, food names, intent, and ambiguous ASR/OCR text, "
        "but only translate the text field for each requested segment. If the source is uncertain, keep the wording conservative; do not invent meaning.\n"
        "Rules: short readable subtitle sentences, no repeated words, suitable for voice-over.\n"
        f"Segments: {json.dumps(payload, ensure_ascii=False)}"
    )
    response = provider.generate(
        AiRequest(prompt=prompt, system="You are a professional subtitle translator and rewriter.")
    )
    return _parse_translation_response(response.text, payload)


def _payload_with_translation_style(
    provider: AiProviderBase | TranslationProvider,
    payload: list[dict[str, Any]],
    mode: RewriteMode,
    length_policy: str,
) -> list[dict[str, Any]]:
    provider_name = str(getattr(provider, "name", "") or "").strip().casefold()
    if provider_name not in {
        "auto",
        "groq",
        "openai_compatible",
        "ninerouter",
        "krouter",
        "high_quality_api",
        "api",
        "ai",
        "gemini",
        "openai",
    }:
        return payload
    return [
        {
            **item,
            "rewrite_mode": str(mode.value),
            "length_policy": str(length_policy or ""),
        }
        for item in payload
    ]


def _payload_with_context(
    all_lines: list[SubtitleLine],
    target_lines: list[SubtitleLine],
    *,
    radius: int = 4,
) -> list[dict[str, Any]]:
    by_index = {line.index: line for line in all_lines}
    ordered_indices = [line.index for line in all_lines]
    position_by_index = {index: position for position, index in enumerate(ordered_indices)}
    video_context = _document_video_context(all_lines)
    payload: list[dict[str, Any]] = []
    for payload_position, line in enumerate(target_lines):
        position = position_by_index.get(line.index, 0)
        before_indices = ordered_indices[max(0, position - radius) : position]
        after_indices = ordered_indices[position + 1 : position + 1 + radius]
        item = {
            "index": line.index,
            "start_ms": line.start_ms,
            "end_ms": line.end_ms,
            "text": line.text,
            "context_before": [
                {"index": item, "text": by_index[item].text}
                for item in before_indices
                if item in by_index and by_index[item].text.strip()
            ],
            "context_after": [
                {"index": item, "text": by_index[item].text}
                for item in after_indices
                if item in by_index and by_index[item].text.strip()
            ],
        }
        if payload_position == 0 and video_context:
            item["video_context"] = video_context
        payload.append(item)
    return payload


def _document_video_context(lines: list[SubtitleLine], *, max_chars: int = 6000) -> str:
    context_lines: list[str] = []
    total = len(lines)
    if total <= 120:
        selected = lines
    else:
        selected = [*lines[:50], *lines[max(50, total // 2 - 20) : max(50, total // 2 - 20) + 40], *lines[-50:]]
    for line in selected:
        text = " ".join(str(line.text or "").split())
        if text:
            context_lines.append(f"{line.index}. {text}")
        if sum(len(item) + 1 for item in context_lines) >= max_chars:
            break
    return "\n".join(context_lines)[:max_chars]


def _items_to_translation_map(items: list[dict[str, Any]]) -> dict[int, str]:
    result: dict[int, str] = {}
    for fallback_index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        try:
            index = int(item.get("index", fallback_index))
        except (TypeError, ValueError):
            continue
        text = str(item.get("translation") or "").strip()
        if text:
            result[index] = text
    return result


def _parse_translation_response(text: str, fallback_payload: list[dict]) -> dict[int, str]:
    cleaned = _strip_json_fence(text)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        return {int(item["index"]): str(item["text"]) for item in fallback_payload}

    segments = data.get("segments") if isinstance(data, dict) else data
    if not isinstance(segments, list):
        return {int(item["index"]): str(item["text"]) for item in fallback_payload}

    result: dict[int, str] = {}
    for item in segments:
        if not isinstance(item, dict):
            continue
        try:
            index = int(item.get("index"))
        except (TypeError, ValueError):
            continue
        text_value = str(item.get("translation") or "").strip()
        if text_value:
            result[index] = text_value
    return result


def _strip_json_fence(text: str) -> str:
    cleaned = (text or "").strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, re.DOTALL | re.IGNORECASE)
    if fence:
        return fence.group(1).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end > start:
        return cleaned[start : end + 1]
    return cleaned


def _chunks(lines: list[SubtitleLine], size: int) -> Iterable[list[SubtitleLine]]:
    for index in range(0, len(lines), size):
        yield lines[index : index + size]


def _retry_backoff_seconds(attempt: int, *, base: float = 0.8, cap: float = 8.0) -> float:
    return min(cap, base * (2 ** max(0, int(attempt))))


def _default_resume_path(
    provider: AiProviderBase | TranslationProvider,
    document: SubtitleDocument,
    target_language: str,
    source_language: str,
    mode: RewriteMode,
    length_policy: str,
) -> Path:
    resume_dir = TEMP_DIR / "translation_resume"
    name = getattr(provider, "cache_identity", None) or getattr(provider, "name", provider.__class__.__name__)
    fingerprint_payload = {
        "provider": name,
        "target": target_language,
        "source": source_language or document.language,
        "mode": str(mode.value),
        "length": length_policy,
        "lines": [(line.index, line.start_ms, line.end_ms, line.text) for line in document.lines],
    }
    digest = hashlib.sha256(
        json.dumps(fingerprint_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    return resume_dir / f"{digest}.json"


def _load_resume_translations(path: Path) -> dict[int, str]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    raw = data.get("translations") if isinstance(data, dict) else {}
    if not isinstance(raw, dict):
        return {}
    output: dict[int, str] = {}
    for key, value in raw.items():
        try:
            output[int(key)] = str(value)
        except (TypeError, ValueError):
            continue
    return output


def _save_resume_translations(path: Path, translations: dict[int, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"updated_at": time.time(), "translations": {str(key): value for key, value in translations.items()}}
    tmp_path = path.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(path)


def _emit_subtitle_progress(
    callback: Callable[..., None],
    progress: TranslationProgress,
    *,
    fallback_done: int,
    fallback_total: int,
) -> None:
    try:
        callback(progress)
    except TypeError:
        callback(fallback_done, fallback_total)
