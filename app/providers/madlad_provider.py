from __future__ import annotations

import ctypes
import json
import logging
import os
import re
from typing import Any

from app.providers.ai_base import AiProviderBase, AiRequest, AiResponse
from app.providers.translation_base import ProgressCallback, TranslationProgress, TranslationProvider, emit_progress

logger = logging.getLogger("ai_video_factory.madlad")

MADLAD_MODEL_ID = "google/madlad400-3b-mt"
MADLAD_MIN_CPU_FREE_RAM_GIB = 18.0
_BYTES_PER_GIB = 1024**3
_MADLAD_MODEL_CACHE: dict[tuple[str, str], tuple[Any, Any, Any]] = {}


def _available_ram_gib() -> float | None:
    available_bytes = _available_ram_bytes()
    if available_bytes is None:
        return None
    return available_bytes / _BYTES_PER_GIB


def _available_ram_bytes() -> int | None:
    if os.name == "nt":
        try:

            class MemoryStatusEx(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = MemoryStatusEx()
            status.dwLength = ctypes.sizeof(MemoryStatusEx)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return None
            return int(status.ullAvailPhys)
        except (AttributeError, OSError, ValueError):
            return None

    try:
        pages = os.sysconf("SC_AVPHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
    except (AttributeError, OSError, ValueError):
        return None
    if not isinstance(pages, int) or not isinstance(page_size, int) or pages <= 0 or page_size <= 0:
        return None
    return int(pages * page_size)


def _ensure_madlad_cpu_memory_available(min_free_gib: float = MADLAD_MIN_CPU_FREE_RAM_GIB) -> None:
    available_gib = _available_ram_gib()
    if available_gib is None:
        logger.info("Could not determine free RAM for MADLAD CPU preflight; continue loading.")
        return
    if available_gib >= min_free_gib:
        return
    raise RuntimeError(
        "MADLAD-400-3B-MT local can khoang "
        f"{min_free_gib:.0f}GiB RAM trong de load tren CPU, hien chi con khoang {available_gib:.1f}GiB. "
        "Neu bat buoc dung MADLAD, hay dong bot ung dung/tang RAM/chay bang GPU. "
        "Neu can chay ngay, chon OPUS-MT auto -> Vietnamese, Google Web, hoac Balanced Offline - NLLB CT2 INT8."
    )


class MadladTranslationProvider(AiProviderBase, TranslationProvider):
    name = "madlad400"

    def __init__(
        self,
        model_id: str = MADLAD_MODEL_ID,
        *,
        device: str = "auto",
        max_input_tokens: int = 512,
        max_output_tokens: int = 256,
    ):
        self.model_id = model_id
        self.device = device
        self.max_input_tokens = max(64, int(max_input_tokens or 512))
        self.max_output_tokens = max(16, int(max_output_tokens or 256))
        self._tokenizer = None
        self._model = None
        self._torch = None
        self._resolved_device = "cpu"

    def preflight(self) -> None:
        torch = self._import_torch_for_preflight()
        resolved_device = self._resolve_device(torch)
        if (self.model_id, resolved_device) in _MADLAD_MODEL_CACHE:
            return
        if resolved_device == "cpu":
            _ensure_madlad_cpu_memory_available()

    def validate_config(self) -> bool:
        try:
            self.preflight()
        except Exception as exc:
            logger.info("MADLAD-400 is not ready: %s", exc)
            return False
        return True

    def supported_languages(self) -> list[str]:
        return ["auto", "ar", "de", "en", "es", "fr", "id", "ja", "ko", "th", "vi", "zh"]

    def translate_texts(
        self,
        texts: list[str],
        source_lang: str,
        target_lang: str,
        progress_callback: ProgressCallback | None = None,
    ) -> list[str]:
        del source_lang
        if not texts:
            return []
        target_code = _target_language_code(target_lang)
        indexed_texts = [(index, str(text or "")) for index, text in enumerate(texts)]
        non_empty = [(index, text) for index, text in indexed_texts if text.strip()]
        output = [text for _index, text in indexed_texts]
        if non_empty:
            translated = self._translate_batch([text for _index, text in non_empty], target_code)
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
                message=f"MADLAD-400 {self.model_id}",
            ),
        )
        return output

    def generate(self, request: AiRequest) -> AiResponse:
        segments = _extract_segments(request.prompt)
        if not segments:
            raise RuntimeError("MADLAD-400 chỉ hỗ trợ dịch phụ đề dạng segments, không hỗ trợ chat/viết kịch bản.")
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
        del source_language, mode, length_policy
        target_code = _target_language_code(target_language)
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

        translated_texts = self._translate_batch([text for _index, text in indexed_texts], target_code)
        translations: dict[int, str] = {}
        for (index, source_text), translated in zip(indexed_texts, translated_texts, strict=True):
            translations[index] = translated.strip() or source_text
        return translations

    def _translate_batch(self, texts: list[str], target_code: str) -> list[str]:
        tokenizer, model, torch = self._load_model()
        prompts = [f"<2{target_code}> {text}" for text in texts]
        encoded = tokenizer(
            prompts,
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

    def _load_model(self):
        if self._tokenizer is not None and self._model is not None and self._torch is not None:
            return self._tokenizer, self._model, self._torch
        try:
            import torch
            from transformers import AutoModelForSeq2SeqLM, AutoTokenizer
        except ImportError as exc:
            raise RuntimeError(
                "Chưa cài dependency cho MADLAD-400. Cài thêm: pip install transformers torch sentencepiece"
            ) from exc

        self._resolved_device = self._resolve_device(torch)
        cache_key = (self.model_id, self._resolved_device)
        cached = _MADLAD_MODEL_CACHE.get(cache_key)
        if cached is not None:
            logger.info("Reuse cached MADLAD model=%s device=%s", self.model_id, self._resolved_device)
            self._tokenizer, self._model, self._torch = cached
            return self._tokenizer, self._model, self._torch

        if self._resolved_device == "cpu":
            _ensure_madlad_cpu_memory_available()
        logger.info("Loading MADLAD model=%s device=%s", self.model_id, self._resolved_device)
        self._tokenizer = AutoTokenizer.from_pretrained(self.model_id)
        self._model = AutoModelForSeq2SeqLM.from_pretrained(self.model_id)
        self._model.to(self._resolved_device)
        self._model.eval()
        self._torch = torch
        _MADLAD_MODEL_CACHE[cache_key] = (self._tokenizer, self._model, self._torch)
        return self._tokenizer, self._model, self._torch

    def _resolve_device(self, torch: Any) -> str:
        if self.device == "auto":
            return "cuda" if torch.cuda.is_available() else "cpu"
        return self.device

    def _import_torch_for_preflight(self) -> Any:
        try:
            import torch
        except ImportError as exc:
            raise RuntimeError(
                "ChÆa cài dependency cho MADLAD-400. Cài thÃm: pip install transformers torch sentencepiece"
            ) from exc
        return torch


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


def _target_language_code(language: str) -> str:
    value = (language or "").strip().casefold()
    mapping = {
        "vietnamese": "vi",
        "tiếng việt": "vi",
        "tieng viet": "vi",
        "vi": "vi",
        "english": "en",
        "en": "en",
        "japanese": "ja",
        "ja": "ja",
        "korean": "ko",
        "ko": "ko",
        "chinese": "zh",
        "zh": "zh",
        "thai": "th",
        "th": "th",
        "french": "fr",
        "fr": "fr",
        "spanish": "es",
        "es": "es",
        "indonesian": "id",
        "id": "id",
        "arabic": "ar",
        "ar": "ar",
        "german": "de",
        "de": "de",
    }
    if value in mapping:
        return mapping[value]
    raise RuntimeError(f"MADLAD-400 chưa có mapping mã ngôn ngữ cho: {language or 'trống'}")
