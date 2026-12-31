from __future__ import annotations

import json
import logging
import re
import unicodedata
from typing import Any

from app.providers.ai_base import AiProviderBase, AiRequest, AiResponse
from app.providers.translation_base import ProgressCallback, TranslationProgress, TranslationProvider, emit_progress

logger = logging.getLogger("ai_video_factory.opus_mt")

OPUS_EN_VI_MODEL_ID = "Helsinki-NLP/opus-mt-en-vi"
OPUS_TO_VI_MODELS = {
    "en": "Helsinki-NLP/opus-mt-en-vi",
    "zh": "Helsinki-NLP/opus-mt-zh-vi",
    "ja": "Helsinki-NLP/opus-mt-ja-vi",
    "fr": "Helsinki-NLP/opus-mt-fr-vi",
    "es": "Helsinki-NLP/opus-mt-es-vi",
}
_OPUS_MODEL_CACHE: dict[tuple[str, str], tuple[Any, Any, Any]] = {}


class LocalAutoViTranslationProvider(AiProviderBase, TranslationProvider):
    name = "local_auto_vi"

    def __init__(self):
        self._providers: dict[str, AiProviderBase] = {}

    def validate_config(self) -> bool:
        return _opus_dependencies_available()

    def supported_languages(self) -> list[str]:
        return ["auto", *sorted(OPUS_TO_VI_MODELS), "vi"]

    def translate_texts(
        self,
        texts: list[str],
        source_lang: str,
        target_lang: str,
        progress_callback: ProgressCallback | None = None,
    ) -> list[str]:
        items = [{"index": index + 1, "text": str(text or "")} for index, text in enumerate(texts)]
        translated = self.translate_segments(items, target_language=target_lang, source_language=source_lang)
        emit_progress(
            progress_callback,
            TranslationProgress(
                engine=self.name,
                done=len(texts),
                total=len(texts),
                chunk=1,
                total_chunks=1,
                message="OPUS-MT auto -> vi",
            ),
        )
        return [translated.get(index + 1, str(text or "")) for index, text in enumerate(texts)]

    def generate(self, request: AiRequest) -> AiResponse:
        segments = _extract_segments(request.prompt)
        if not segments:
            raise RuntimeError("Auto local chi ho tro dich phu de dang segments.")
        target_language = _extract_prompt_field(request.prompt, "Target language") or "Vietnamese"
        source_language = _extract_prompt_field(request.prompt, "Source language") or "auto"
        translations = self.translate_segments(
            segments,
            target_language=target_language,
            source_language=source_language,
        )
        payload = {
            "segments": [
                {
                    "index": int(item.get("index", index + 1)),
                    "translation": translations.get(int(item.get("index", index + 1)), ""),
                }
                for index, item in enumerate(segments)
                if isinstance(item, dict)
            ]
        }
        return AiResponse(
            text=json.dumps(payload, ensure_ascii=False),
            provider=self.name,
            usage={"segments": len(payload["segments"])},
        )

    def translate_segments(
        self,
        segments: list[dict[str, Any]],
        *,
        target_language: str,
        source_language: str = "auto",
        mode: Any = None,
        length_policy: str = "",
    ) -> dict[int, str]:
        if not _is_vietnamese(target_language):
            raise RuntimeError(
                f"Auto local -> vi chi ho tro dich sang Vietnamese, dang nhan: {target_language or 'trong'}"
            )
        source_code = _source_code_for_language(source_language, _segments_sample_text(segments))
        if source_code in OPUS_TO_VI_MODELS:
            provider = self._providers.get(source_code)
            if provider is None:
                provider = OpusMtToViTranslationProvider(source_language=source_code)
                self._providers[source_code] = provider
            return provider.translate_segments(
                segments,
                target_language=target_language,
                source_language=source_code,
                mode=mode,
                length_policy=length_policy,
            )

        raise RuntimeError(
            f"Auto local OPUS chua co pair nhe cho nguon {source_language or source_code} -> Vietnamese. "
            "Hay chon Commercial Local - MADLAD/OPUS neu muon fallback sang MADLAD, "
            "hoac chon Balanced Offline - NLLB CT2/Argos/Libre."
        )


class OpusMtToViTranslationProvider(AiProviderBase, TranslationProvider):
    name = "opus_to_vi"

    def __init__(
        self,
        model_id: str = "",
        *,
        source_language: str = "auto",
        device: str = "auto",
        max_input_tokens: int = 256,
        max_output_tokens: int = 192,
    ):
        self.model_id = model_id
        self.source_language = source_language
        self.device = device
        self.max_input_tokens = max(64, int(max_input_tokens or 256))
        self.max_output_tokens = max(16, int(max_output_tokens or 192))
        self._tokenizer = None
        self._model = None
        self._torch = None
        self._resolved_device = "cpu"
        self._loaded_model_id = ""

    def validate_config(self) -> bool:
        return _opus_dependencies_available()

    def supported_languages(self) -> list[str]:
        return ["auto", *sorted(OPUS_TO_VI_MODELS), "vi"]

    def translate_texts(
        self,
        texts: list[str],
        source_lang: str,
        target_lang: str,
        progress_callback: ProgressCallback | None = None,
    ) -> list[str]:
        if not _is_vietnamese(target_lang):
            raise RuntimeError(f"OPUS-MT -> vi chi ho tro dich sang Vietnamese, dang nhan: {target_lang or 'trong'}")
        if not texts:
            return []

        indexed_texts = [(index, str(text or "")) for index, text in enumerate(texts)]
        non_empty = [(index, text) for index, text in indexed_texts if text.strip()]
        output = [text for _index, text in indexed_texts]
        if non_empty:
            sample_text = " ".join(text for _index, text in non_empty[:5])
            normalized_source = _normalize_language(source_lang)
            source_hint = self.source_language if normalized_source in {"", "auto", "und", "unknown"} else source_lang
            source_code = _source_code_for_language(source_hint, sample_text)
            model_id = self.model_id or OPUS_TO_VI_MODELS.get(source_code, "")
            if not model_id:
                raise RuntimeError(f"Chua co OPUS-MT pair nhe cho nguon {source_lang or source_code} -> Vietnamese")
            translated = self._translate_batch([text for _index, text in non_empty], model_id)
            for (index, source_text), translated_text in zip(non_empty, translated, strict=False):
                output[index] = str(translated_text or source_text).strip() or source_text

        emit_progress(
            progress_callback,
            TranslationProgress(
                engine=self.name,
                done=len(texts),
                total=len(texts),
                chunk=1,
                total_chunks=1,
                message=self.model_id or "OPUS-MT auto -> vi",
            ),
        )
        return output

    def generate(self, request: AiRequest) -> AiResponse:
        segments = _extract_segments(request.prompt)
        if not segments:
            raise RuntimeError("OPUS-MT chi ho tro dich phu de dang segments.")
        target_language = _extract_prompt_field(request.prompt, "Target language") or "Vietnamese"
        source_language = _extract_prompt_field(request.prompt, "Source language") or "English"
        translations = self.translate_segments(
            segments,
            target_language=target_language,
            source_language=source_language,
        )
        payload = {
            "segments": [
                {
                    "index": int(item.get("index", index + 1)),
                    "translation": translations.get(int(item.get("index", index + 1)), ""),
                }
                for index, item in enumerate(segments)
                if isinstance(item, dict)
            ]
        }
        return AiResponse(
            text=json.dumps(payload, ensure_ascii=False),
            provider=self.name,
            usage={"model": self.model_id, "device": self._resolved_device, "segments": len(payload["segments"])},
        )

    def translate_segments(
        self,
        segments: list[dict[str, Any]],
        *,
        target_language: str,
        source_language: str = "auto",
        mode: Any = None,
        length_policy: str = "",
    ) -> dict[int, str]:
        del mode, length_policy
        if not _is_vietnamese(target_language):
            raise RuntimeError(
                f"OPUS-MT -> vi chi ho tro dich sang Vietnamese, dang nhan: {target_language or 'trong'}"
            )

        indexed_texts: list[tuple[int, str]] = []
        for fallback_index, item in enumerate(segments, start=1):
            if not isinstance(item, dict):
                continue
            try:
                index = int(item.get("index", fallback_index))
            except (TypeError, ValueError):
                continue
            text = str(item.get("text") or "").strip()
            if text:
                indexed_texts.append((index, text))
        if not indexed_texts:
            return {}

        sample_text = " ".join(text for _index, text in indexed_texts[:5])
        normalized_source = _normalize_language(source_language)
        source_hint = self.source_language if normalized_source in {"", "auto", "und", "unknown"} else source_language
        source_code = _source_code_for_language(source_hint, sample_text)
        model_id = self.model_id or OPUS_TO_VI_MODELS.get(source_code, "")
        if not model_id:
            raise RuntimeError(f"Chua co OPUS-MT pair nhe cho nguon {source_language or source_code} -> Vietnamese")

        translated_texts = self._translate_batch([text for _index, text in indexed_texts], model_id)
        translations: dict[int, str] = {}
        for (index, source_text), translated in zip(indexed_texts, translated_texts, strict=True):
            translations[index] = translated.strip() or source_text
        return translations

    def _translate_batch(self, texts: list[str], model_id: str) -> list[str]:
        tokenizer, model, torch = self._load_model(model_id)
        encoded = tokenizer(
            texts,
            return_tensors="pt",
            padding=True,
            truncation=True,
            max_length=self.max_input_tokens,
        )
        encoded = {key: value.to(self._resolved_device) for key, value in encoded.items()}
        with torch.inference_mode():
            outputs = model.generate(
                **encoded,
                max_new_tokens=self.max_output_tokens,
                num_beams=4,
            )
        return tokenizer.batch_decode(outputs, skip_special_tokens=True)

    def _load_model(self, model_id: str):
        if (
            self._tokenizer is not None
            and self._model is not None
            and self._torch is not None
            and self._loaded_model_id == model_id
        ):
            return self._tokenizer, self._model, self._torch
        try:
            import torch
            from transformers import AutoModelForSeq2SeqLM, AutoTokenizer
        except ImportError as exc:
            raise RuntimeError(
                "Chua cai dependency cho OPUS-MT. Cai them: pip install torch transformers sentencepiece sacremoses"
            ) from exc

        if self.device == "auto":
            self._resolved_device = "cuda" if torch.cuda.is_available() else "cpu"
        else:
            self._resolved_device = self.device
        cache_key = (model_id, self._resolved_device)
        cached = _OPUS_MODEL_CACHE.get(cache_key)
        if cached is not None:
            logger.info("Reuse cached OPUS-MT model=%s device=%s", model_id, self._resolved_device)
            self._tokenizer, self._model, self._torch = cached
            self._loaded_model_id = model_id
            return self._tokenizer, self._model, self._torch

        logger.info("Loading OPUS-MT model=%s device=%s", model_id, self._resolved_device)
        self._tokenizer = AutoTokenizer.from_pretrained(model_id)
        self._model = AutoModelForSeq2SeqLM.from_pretrained(model_id)
        self._model.to(self._resolved_device)
        self._model.eval()
        self._torch = torch
        self._loaded_model_id = model_id
        _OPUS_MODEL_CACHE[cache_key] = (self._tokenizer, self._model, self._torch)
        return self._tokenizer, self._model, self._torch


class OpusMtEnViTranslationProvider(OpusMtToViTranslationProvider):
    name = "opus_en_vi"

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("model_id", OPUS_EN_VI_MODEL_ID)
        kwargs.setdefault("source_language", "en")
        super().__init__(*args, **kwargs)

    def translate_segments(
        self,
        segments: list[dict[str, Any]],
        *,
        target_language: str,
        source_language: str = "auto",
        mode: Any = None,
        length_policy: str = "",
    ) -> dict[int, str]:
        if not _is_english_or_auto(source_language):
            raise RuntimeError(f"OPUS-MT en->vi chi ho tro nguon English, dang nhan: {source_language or 'trong'}")
        return super().translate_segments(
            segments,
            target_language=target_language,
            source_language="en",
            mode=mode,
            length_policy=length_policy,
        )

    def translate_texts(
        self,
        texts: list[str],
        source_lang: str,
        target_lang: str,
        progress_callback: ProgressCallback | None = None,
    ) -> list[str]:
        if not _is_english_or_auto(source_lang):
            raise RuntimeError(f"OPUS-MT en->vi chi ho tro nguon English, dang nhan: {source_lang or 'trong'}")
        return super().translate_texts(texts, "en", target_lang, progress_callback=progress_callback)


def _opus_dependencies_available() -> bool:
    try:
        import sacremoses  # noqa: F401
        import sentencepiece  # noqa: F401
        import torch  # noqa: F401
        import transformers  # noqa: F401
    except ImportError as exc:
        logger.info("OPUS-MT is not ready: %s", exc)
        return False
    return True


def _extract_segments(prompt: str) -> list[dict[str, Any]]:
    match = re.search(r"Segments:\s*(\[.*\])\s*$", prompt or "", re.DOTALL)
    if not match:
        return []
    try:
        data = json.loads(match.group(1))
    except json.JSONDecodeError:
        return []
    return data if isinstance(data, list) else []


def _extract_prompt_field(prompt: str, field_name: str) -> str:
    match = re.search(rf"^{re.escape(field_name)}:\s*(.+)$", prompt or "", re.MULTILINE)
    return match.group(1).strip() if match else ""


def _is_vietnamese(language: str) -> bool:
    value = _normalize_language(language)
    return value in {"vietnamese", "tieng viet", "vi", "vie"}


def _is_english_or_auto(language: str) -> bool:
    value = _normalize_language(language)
    return value in {"", "auto", "und", "unknown", "english", "en", "eng"}


def _normalize_language(language: str) -> str:
    value = (language or "").strip().casefold()
    return unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")


def _source_code_for_language(language: str, sample_text: str = "") -> str:
    value = _normalize_language(language)
    aliases = {
        "": "",
        "auto": "",
        "und": "",
        "unknown": "",
        "english": "en",
        "eng": "en",
        "en": "en",
        "chinese": "zh",
        "mandarin": "zh",
        "zho": "zh",
        "cmn": "zh",
        "zh": "zh",
        "zh-cn": "zh",
        "zh-tw": "zh",
        "japanese": "ja",
        "jpn": "ja",
        "ja": "ja",
        "french": "fr",
        "fra": "fr",
        "fre": "fr",
        "fr": "fr",
        "spanish": "es",
        "spa": "es",
        "es": "es",
        "korean": "ko",
        "kor": "ko",
        "ko": "ko",
        "thai": "th",
        "tha": "th",
        "th": "th",
        "indonesian": "id",
        "ind": "id",
        "id": "id",
        "arabic": "ar",
        "ara": "ar",
        "ar": "ar",
    }
    code = aliases.get(value, value)
    return code or _detect_source_code_from_text(sample_text)


def _detect_source_code_from_text(text: str) -> str:
    if re.search(r"[\uac00-\ud7af]", text or ""):
        return "ko"
    if re.search(r"[\u3040-\u30ff]", text or ""):
        return "ja"
    if re.search(r"[\u4e00-\u9fff]", text or ""):
        return "zh"
    if re.search(r"[\u0e00-\u0e7f]", text or ""):
        return "th"
    if re.search(r"[\u0600-\u06ff]", text or ""):
        return "ar"
    return "en"


def _segments_sample_text(segments: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for item in segments[:8]:
        if isinstance(item, dict):
            text = str(item.get("text") or "").strip()
            if text:
                parts.append(text)
    return " ".join(parts)
