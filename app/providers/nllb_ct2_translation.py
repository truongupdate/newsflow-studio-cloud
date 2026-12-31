from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import Any

from app.providers.translation_base import (
    CachedTranslationMixin,
    ProgressCallback,
    TranslationProgress,
    TranslationProvider,
    chunked,
    detect_language_from_text,
    emit_progress,
    nllb_language_code,
    normalize_language_code,
)

logger = logging.getLogger("ai_video_factory.translation.nllb_ct2")

DEFAULT_NLLB_MODEL_PATH = Path("models") / "nllb_ct2"
DEFAULT_NLLB_SOURCE_REPO = "facebook/nllb-200-distilled-600M"


class NllbCt2TranslationProvider(CachedTranslationMixin, TranslationProvider):
    name = "nllb_ct2"

    def __init__(
        self,
        model_path: str | Path = DEFAULT_NLLB_MODEL_PATH,
        *,
        device: str = "auto",
        quantization: str = "int8",
        batch_size: int = 16,
        enable_cache: bool = True,
    ):
        super().__init__(enable_cache=enable_cache)
        self.model_path = Path(model_path)
        self.device = (device or "auto").strip().lower()
        self.quantization = (quantization or "int8").strip().lower()
        self.batch_size = max(1, int(batch_size or 16))
        self._translator: Any | None = None
        self._tokenizer: Any | None = None
        self._resolved_device = "cpu"
        self._logged_usage = False

    def validate_config(self) -> bool:
        return self._model_file().exists() and self.model_path.is_dir()

    def supported_languages(self) -> list[str]:
        return ["ar", "de", "en", "es", "fr", "id", "ja", "ko", "ru", "th", "vi", "zh"]

    def _translate_uncached_texts(
        self,
        texts: list[str],
        source_lang: str,
        target_lang: str,
        progress_callback: ProgressCallback | None = None,
    ) -> list[str]:
        if not self.validate_config():
            raise RuntimeError(
                f"Chua co NLLB CTranslate2 model tai {self.model_path}. "
                "Vao Settings > Translation va bam Download NLLB model, hoac tro toi thu muc da convert san."
            )
        if not self._logged_usage:
            logger.info("Đang dùng NLLB-200 distilled 600M INT8 để dịch offline.")
            self._logged_usage = True
        translator, tokenizer = self._load_model()
        source_hint = source_lang
        if normalize_language_code(source_hint) in {"", "auto"}:
            source_hint = detect_language_from_text(" ".join(texts[:8]))
        source_code = nllb_language_code(source_hint, default="eng_Latn")
        target_code = nllb_language_code(target_lang, default="vie_Latn")
        if normalize_language_code(target_lang) == "auto":
            raise RuntimeError("NLLB can ngon ngu dich dich cu the, khong dung target auto.")

        output: list[str] = []
        total = len(texts)
        for batch in chunked(texts, self.batch_size):
            source_tokens = [self._encode(tokenizer, text, _source_code_for_text(source_code, text)) for text in batch]
            target_prefix = [[target_code] for _ in source_tokens]
            results = translator.translate_batch(
                source_tokens,
                target_prefix=target_prefix,
                beam_size=4,
                max_decoding_length=256,
                batch_type="tokens",
            )
            for source_text, result in zip(batch, results, strict=False):
                tokens = list(result.hypotheses[0]) if result.hypotheses else []
                if tokens and tokens[0] == target_code:
                    tokens = tokens[1:]
                text = self._decode(tokenizer, tokens).strip()
                output.append(text or source_text)
            emit_progress(
                progress_callback,
                TranslationProgress(engine=self.name, done=len(output), total=total, message="nllb batch"),
            )
        return output

    def _load_model(self):
        if self._translator is not None and self._tokenizer is not None:
            return self._translator, self._tokenizer
        try:
            import ctranslate2
            from transformers import AutoTokenizer
        except ImportError as exc:
            raise RuntimeError(
                "Chua cai dependency cho NLLB CTranslate2. Cai them: pip install ctranslate2 transformers sentencepiece huggingface_hub"
            ) from exc

        self._resolved_device = _resolve_device(self.device)
        compute_type = (
            self.quantization
            if self._resolved_device == "cpu"
            else ("float16" if self.quantization == "float16" else self.quantization)
        )
        self._translator = ctranslate2.Translator(
            str(self.model_path), device=self._resolved_device, compute_type=compute_type
        )
        # NLLB's tokenizer is not a Mistral tokenizer; enabling this compatibility
        # flag byte-splits CJK text and breaks Chinese -> Vietnamese translation.
        self._tokenizer = AutoTokenizer.from_pretrained(str(self.model_path), local_files_only=True)
        return self._translator, self._tokenizer

    def _model_file(self) -> Path:
        return self.model_path / "model.bin"

    @staticmethod
    def _encode(tokenizer: Any, text: str, source_code: str) -> list[str]:
        try:
            tokenizer.src_lang = source_code
        except (AttributeError, ValueError, KeyError):
            # Một số tokenizer không hỗ trợ gán src_lang trực tiếp; bỏ qua an toàn
            # và để tokenizer dùng ngôn ngữ nguồn mặc định.
            pass
        ids = tokenizer.encode(str(text or ""))
        return tokenizer.convert_ids_to_tokens(ids)

    @staticmethod
    def _decode(tokenizer: Any, tokens: list[str]) -> str:
        ids = tokenizer.convert_tokens_to_ids(tokens)
        return tokenizer.decode(ids, skip_special_tokens=True)

    @classmethod
    def download_model(
        cls,
        model_path: str | Path = DEFAULT_NLLB_MODEL_PATH,
        *,
        source_repo: str = DEFAULT_NLLB_SOURCE_REPO,
        quantization: str = "int8",
        progress_callback: ProgressCallback | None = None,
    ) -> Path:
        target_path = Path(model_path)
        target_path.mkdir(parents=True, exist_ok=True)
        if (target_path / "model.bin").exists():
            emit_progress(
                progress_callback,
                TranslationProgress(engine=cls.name, done=100, total=100, message="model already available"),
            )
            return target_path
        emit_progress(
            progress_callback, TranslationProgress(engine=cls.name, done=0, total=100, message="download start")
        )
        try:
            from ctranslate2.converters import TransformersConverter
            from huggingface_hub import snapshot_download
        except ImportError as exc:
            raise RuntimeError(
                "Chua cai dependency de tai/convert NLLB. Cai them: pip install ctranslate2 transformers sentencepiece huggingface_hub"
            ) from exc

        source_dir = snapshot_download(repo_id=source_repo)
        emit_progress(
            progress_callback, TranslationProgress(engine=cls.name, done=45, total=100, message="downloaded source")
        )
        converter = TransformersConverter(source_dir)
        converter.convert(str(target_path), quantization=quantization, force=True)
        for name in [
            "tokenizer.json",
            "tokenizer_config.json",
            "special_tokens_map.json",
            "sentencepiece.bpe.model",
            "spiece.model",
        ]:
            source_file = Path(source_dir) / name
            if source_file.exists():
                shutil.copy2(source_file, target_path / name)
        emit_progress(
            progress_callback, TranslationProgress(engine=cls.name, done=100, total=100, message="converted ct2")
        )
        return target_path


def _resolve_device(device: str) -> str:
    value = (device or "auto").strip().lower()
    if value != "auto":
        return value
    try:
        import ctranslate2

        return "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
    except Exception:
        return "cpu"


def _source_code_for_text(source_code: str, text: str) -> str:
    if source_code == "zho_Hans" and _looks_traditional_chinese(text):
        return "zho_Hant"
    return source_code


_TRADITIONAL_CHINESE_HINTS = set("剛塊電個這麼為與會來還說時後裏裡門車萬錢臺台妳們應該讓過從對聽開關")


def _looks_traditional_chinese(text: str) -> bool:
    return any(char in _TRADITIONAL_CHINESE_HINTS for char in text or "")
