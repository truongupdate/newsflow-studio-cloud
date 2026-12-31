from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import re
import sqlite3
import threading
import time
import unicodedata
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.config import DATA_DIR
from app.providers.ai_base import AiRequest

logger = logging.getLogger("ai_video_factory.translation")

ProgressCallback = Callable[..., None]
TRANSLATION_CACHE_PATH = DATA_DIR / "translation_cache.sqlite3"


@dataclass(slots=True)
class TranslationProgress:
    engine: str
    done: int
    total: int
    chunk: int = 0
    total_chunks: int = 0
    lines_per_minute: float = 0.0
    message: str = ""


class TranslationProvider(ABC):
    name = "translation"

    @abstractmethod
    def validate_config(self) -> bool:
        raise NotImplementedError

    @abstractmethod
    def supported_languages(self) -> list[str]:
        raise NotImplementedError

    @abstractmethod
    def translate_texts(
        self,
        texts: list[str],
        source_lang: str,
        target_lang: str,
        progress_callback: ProgressCallback | None = None,
    ) -> list[str]:
        raise NotImplementedError

    def translate_srt_items(
        self,
        items: list[dict[str, Any]],
        source_lang: str,
        target_lang: str,
        chunk_size: int = 30,
        progress_callback: ProgressCallback | None = None,
    ) -> list[dict[str, Any]]:
        output: list[dict[str, Any]] = []
        total = len(items)
        started = time.monotonic()
        chunks = list(chunked(items, max(1, chunk_size)))
        for chunk_index, chunk in enumerate(chunks, start=1):
            texts = [str(item.get("text") or "") for item in chunk]
            translated = self.translate_texts(texts, source_lang, target_lang, progress_callback=progress_callback)
            for item, translation in zip(chunk, translated, strict=False):
                updated = dict(item)
                updated["translation"] = translation
                output.append(updated)
            done = len(output)
            emit_progress(
                progress_callback,
                TranslationProgress(
                    engine=self.name,
                    done=done,
                    total=total,
                    chunk=chunk_index,
                    total_chunks=len(chunks),
                    lines_per_minute=lines_per_minute(done, started),
                    message=f"chunk {chunk_index}/{len(chunks)}",
                ),
            )
        return output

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
        translated = self.translate_srt_items(
            segments,
            source_lang=source_language,
            target_lang=target_language,
            chunk_size=max(1, len(segments) or 1),
        )
        result: dict[int, str] = {}
        for fallback_index, item in enumerate(translated, start=1):
            try:
                index = int(item.get("index", fallback_index))
            except (TypeError, ValueError):
                continue
            text = str(item.get("translation") or "").strip()
            if text:
                result[index] = text
        return result


class TranslationCache:
    def __init__(self, path: str | Path = TRANSLATION_CACHE_PATH, enabled: bool = True):
        self.path = Path(path)
        self.enabled = enabled
        self._connection: sqlite3.Connection | None = None
        # Translation runs on background worker threads, while a single shared
        # cache instance may be reused across them. A lock plus a thread-safe
        # connection prevents sqlite3 "objects created in a thread can only be
        # used in that same thread" and "database is locked" errors.
        self._lock = threading.Lock()

    def get(self, engine: str, source_lang: str, target_lang: str, text: str) -> str | None:
        if not self.enabled or not text:
            return None
        key = self._key(engine, source_lang, target_lang, text)
        with self._lock:
            connection = self._connect()
            row = connection.execute(
                "select translated_text from translations where cache_key = ?",
                (key,),
            ).fetchone()
        return str(row[0]) if row else None

    def set(self, engine: str, source_lang: str, target_lang: str, text: str, translated_text: str) -> None:
        if not self.enabled or not text or not translated_text:
            return
        row = (
            self._key(engine, source_lang, target_lang, text),
            engine,
            normalize_language_code(source_lang) or "auto",
            normalize_language_code(target_lang),
            text,
            translated_text,
            time.time(),
        )
        with self._lock:
            connection = self._connect()
            connection.execute(
                """
                insert or replace into translations
                (cache_key, engine, source_lang, target_lang, source_text, translated_text, updated_at)
                values (?, ?, ?, ?, ?, ?, ?)
                """,
                row,
            )
            connection.commit()

    def _connect(self) -> sqlite3.Connection:
        if self._connection is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # check_same_thread=False because the cache is shared across worker
            # threads (access is serialized by self._lock). A busy timeout and WAL
            # journal improve resilience under concurrent reads/writes.
            self._connection = sqlite3.connect(self.path, check_same_thread=False, timeout=30.0)
            with contextlib.suppress(sqlite3.DatabaseError):
                self._connection.execute("pragma journal_mode=WAL")
            self._connection.execute(
                """
                create table if not exists translations (
                    cache_key text primary key,
                    engine text not null,
                    source_lang text not null,
                    target_lang text not null,
                    source_text text not null,
                    translated_text text not null,
                    updated_at real not null
                )
                """
            )
            self._connection.execute(
                "create index if not exists idx_translations_lang on translations(engine, source_lang, target_lang)"
            )
            self._connection.commit()
        return self._connection

    @staticmethod
    def _key(engine: str, source_lang: str, target_lang: str, text: str) -> str:
        payload = json.dumps(
            {
                "engine": engine,
                "source": normalize_language_code(source_lang) or "auto",
                "target": normalize_language_code(target_lang),
                "text": " ".join((text or "").split()),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class CachedTranslationMixin:
    name = "translation"

    def __init__(self, *, cache: TranslationCache | None = None, enable_cache: bool = True):
        self.cache = cache or TranslationCache(enabled=enable_cache)

    def _translate_uncached_texts(
        self,
        texts: list[str],
        source_lang: str,
        target_lang: str,
        progress_callback: ProgressCallback | None = None,
    ) -> list[str]:
        raise NotImplementedError

    def translate_texts(
        self,
        texts: list[str],
        source_lang: str,
        target_lang: str,
        progress_callback: ProgressCallback | None = None,
    ) -> list[str]:
        if not texts:
            return []

        source_code = normalize_language_code(source_lang) or "auto"
        target_code = normalize_language_code(target_lang)
        cache_engine = str(getattr(self, "cache_identity", "") or self.name)
        output: list[str | None] = [None] * len(texts)
        missing_by_key: dict[str, tuple[str, list[int]]] = {}
        for index, text in enumerate(texts):
            value = str(text or "")
            if not value:
                output[index] = ""
                continue
            cached = self.cache.get(cache_engine, source_code, target_code, value)
            if cached is not None and is_usable_translation(value, cached, target_code):
                output[index] = cached
            else:
                dedupe_key = " ".join(value.split())
                if dedupe_key in missing_by_key:
                    missing_by_key[dedupe_key][1].append(index)
                else:
                    missing_by_key[dedupe_key] = (value, [index])

        if missing_by_key:
            missing_texts = [source_text for source_text, _positions in missing_by_key.values()]
            translated = self._translate_uncached_texts(missing_texts, source_code, target_code, progress_callback)
            for (source_text, positions), translated_text in zip(missing_by_key.values(), translated, strict=False):
                final_text = str(translated_text or source_text)
                for position in positions:
                    output[position] = final_text
                if is_usable_translation(source_text, final_text, target_code):
                    self.cache.set(cache_engine, source_code, target_code, source_text, final_text)

        return [str(item or texts[index] or "") for index, item in enumerate(output)]


COMMON_TRANSLATION_LANGUAGES: list[str] = [
    "auto",
    "ar",
    "de",
    "en",
    "es",
    "fr",
    "id",
    "ja",
    "ko",
    "ru",
    "th",
    "vi",
    "zh",
]


class ChunkedCachingTranslationProvider(CachedTranslationMixin, TranslationProvider):
    """Base for providers that translate SRT items chunk-by-chunk with caching.

    The cache lookup, dedupe-by-text, chunking, cache writes and progress emission
    used to be copy-pasted across the custom/gemini/openai translation providers.
    Subclasses only implement ``_translate_chunk_items`` to translate one chunk.
    """

    chunk_progress_message = "chunk"

    def _not_configured_message(self) -> str:
        return "Translation provider chua duoc cau hinh."

    def _ensure_ready(self) -> None:
        if not self.validate_config():
            raise RuntimeError(self._not_configured_message())

    def _cache_namespace(self, items: list[dict[str, Any]]) -> str:
        del items
        return str(getattr(self, "cache_identity", "") or self.name)

    def _cache_source_text(self, item: dict[str, Any]) -> str:
        return str(item.get("text") or "")

    def _translate_chunk_items(
        self,
        items: list[dict[str, Any]],
        source_lang: str,
        target_lang: str,
    ) -> list[dict[str, Any]]:
        raise NotImplementedError

    def _translate_uncached_texts(
        self,
        texts: list[str],
        source_lang: str,
        target_lang: str,
        progress_callback: ProgressCallback | None = None,
    ) -> list[str]:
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
        self._ensure_ready()
        cache_namespace = self._cache_namespace(items)
        output_by_position: dict[int, dict[str, Any]] = {}
        missing_by_text: dict[str, tuple[dict[str, Any], str, list[int]]] = {}
        for position, item in enumerate(items):
            text = str(item.get("text") or "")
            if not text:
                output_by_position[position] = {**item, "translation": ""}
                continue
            cache_source_text = self._cache_source_text(item)
            cached = self.cache.get(cache_namespace, source_lang, target_lang, cache_source_text)
            if cached is None:
                dedupe_key = " ".join(cache_source_text.split())
                if dedupe_key in missing_by_text:
                    missing_by_text[dedupe_key][2].append(position)
                else:
                    missing_by_text[dedupe_key] = (item, cache_source_text, [position])
                continue
            output_by_position[position] = {**item, "translation": cached}

        missing = [
            (positions, item, cache_source_text) for item, cache_source_text, positions in missing_by_text.values()
        ]
        chunks = list(chunked(missing, max(1, chunk_size)))
        started = time.monotonic()
        for chunk_index, chunk in enumerate(chunks, start=1):
            position_groups = [positions for positions, _item, _cst in chunk]
            chunk_items = [item for _positions, item, _cst in chunk]
            cache_source_texts = [cst for _positions, _item, cst in chunk]
            translated_items = self._translate_chunk_items(chunk_items, source_lang, target_lang)
            for positions, source_item, cache_source_text, translated_item in zip(
                position_groups, chunk_items, cache_source_texts, translated_items, strict=False
            ):
                translated_text = str(translated_item.get("translation") or source_item.get("text") or "")
                for position in positions:
                    output_by_position[position] = {**items[position], "translation": translated_text}
                self.cache.set(cache_namespace, source_lang, target_lang, cache_source_text, translated_text)
            done = len(output_by_position)
            emit_progress(
                progress_callback,
                TranslationProgress(
                    engine=self.name,
                    done=done,
                    total=len(items),
                    chunk=chunk_index,
                    total_chunks=len(chunks),
                    lines_per_minute=lines_per_minute(done, started),
                    message=self.chunk_progress_message,
                ),
            )
        return [
            output_by_position.get(position, {**item, "translation": str(item.get("text") or "")})
            for position, item in enumerate(items)
        ]


class AiClientTranslationProvider(ChunkedCachingTranslationProvider):
    """Subtitle translation backed by an ``AiProviderBase`` (generate-based LLM).

    Gemini and OpenAI translation providers were byte-for-byte identical except for
    the wrapped AI client, the engine name, and a few user-facing strings. They now
    share this base and only supply ``name`` plus the underlying provider.
    """

    system_prompt = "You are a professional subtitle translator. Return JSON only."
    temperature = 0.2
    max_tokens = 4096

    def __init__(
        self,
        ai_provider: Any,
        *,
        enable_cache: bool = True,
        smooth_vietnamese: bool = True,
    ):
        super().__init__(enable_cache=enable_cache)
        self._provider = ai_provider
        self.smooth_vietnamese = smooth_vietnamese

    def supported_languages(self) -> list[str]:
        return list(COMMON_TRANSLATION_LANGUAGES)

    def _translate_chunk_items(
        self,
        items: list[dict[str, Any]],
        source_lang: str,
        target_lang: str,
    ) -> list[dict[str, Any]]:
        prompt = build_subtitle_translation_prompt(
            items,
            source_lang,
            target_lang,
            smooth_vietnamese=self.smooth_vietnamese,
        )
        response = self._provider.generate(
            AiRequest(
                prompt=prompt,
                system=self.system_prompt,
                temperature=self.temperature,
                max_tokens=self.max_tokens,
            )
        )
        return parse_json_segments_response(response.text, items)


LANGUAGE_ALIASES: dict[str, str] = {
    "": "",
    "auto": "auto",
    "und": "auto",
    "unknown": "auto",
    "vietnamese": "vi",
    "tieng viet": "vi",
    "tiếng việt": "vi",
    "vi": "vi",
    "vie": "vi",
    "english": "en",
    "en": "en",
    "eng": "en",
    "chinese": "zh",
    "mandarin": "zh",
    "zh": "zh",
    "zh-cn": "zh",
    "zh_hans": "zh",
    "zho": "zh",
    "japanese": "ja",
    "ja": "ja",
    "jpn": "ja",
    "korean": "ko",
    "ko": "ko",
    "kor": "ko",
    "thai": "th",
    "th": "th",
    "tha": "th",
    "french": "fr",
    "fr": "fr",
    "fra": "fr",
    "spanish": "es",
    "es": "es",
    "spa": "es",
    "indonesian": "id",
    "id": "id",
    "ind": "id",
    "arabic": "ar",
    "ar": "ar",
    "ara": "ar",
    "german": "de",
    "de": "de",
    "deu": "de",
    "russian": "ru",
    "ru": "ru",
    "rus": "ru",
}

NLLB_LANGUAGE_CODES: dict[str, str] = {
    "ar": "arb_Arab",
    "de": "deu_Latn",
    "en": "eng_Latn",
    "es": "spa_Latn",
    "fr": "fra_Latn",
    "id": "ind_Latn",
    "ja": "jpn_Jpan",
    "ko": "kor_Hang",
    "ru": "rus_Cyrl",
    "th": "tha_Thai",
    "vi": "vie_Latn",
    "zh": "zho_Hans",
}


def normalize_language_code(language: str) -> str:
    value = (language or "").strip().casefold()
    if value in LANGUAGE_ALIASES:
        return LANGUAGE_ALIASES[value]
    ascii_value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    return LANGUAGE_ALIASES.get(ascii_value, ascii_value)


def nllb_language_code(language: str, *, default: str = "eng_Latn") -> str:
    value = normalize_language_code(language)
    if value in {"", "auto"}:
        return default
    return NLLB_LANGUAGE_CODES.get(value, value)


def detect_language_from_text(text: str) -> str:
    sample = text or ""
    if re.search(r"[\u4e00-\u9fff]", sample):
        return "zh"
    if re.search(r"[\u3040-\u30ff]", sample):
        return "ja"
    if re.search(r"[\uac00-\ud7af]", sample):
        return "ko"
    if re.search(r"[\u0e00-\u0e7f]", sample):
        return "th"
    if re.search(r"[\u0600-\u06ff]", sample):
        return "ar"
    if re.search(r"[\u0400-\u04ff]", sample):
        return "ru"
    if _has_vietnamese_text_signal(sample):
        return "vi"
    if looks_romanized_cjk_text(sample):
        return "zh"
    return "en"


def contains_cjk(text: str) -> bool:
    return bool(re.search(r"[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]", text or ""))


# Combining diacritics used by Vietnamese tone/quality marks (after NFD decomposition).
# grave, acute, tilde, hook-above, dot-below, circumflex, breve, horn.
_VIETNAMESE_COMBINING_MARKS = frozenset(
    "\u0300\u0301\u0303\u0309\u0323\u0302\u0306\u031b"
)
# Vietnamese base letters that do not exist in plain English (đ, ư, ơ, ă, â, ê, ô...).
_VIETNAMESE_BASE_LETTERS = frozenset("ăĂâÂđĐêÊôÔơƠưƯ")


def _has_vietnamese_text_signal(text: str) -> bool:
    """True if ``text`` carries an unambiguous Vietnamese orthographic signal.

    Uses Unicode NFD decomposition so every accented vowel (à, á, ả, ã, ạ, ề, ộ,
    ữ, ...) is detected by its combining tone mark, instead of enumerating each
    precomposed code point by hand (which historically missed à/á/è/ò and caused
    valid phrases like "xin chào" to be misclassified as non-Vietnamese).
    """
    value = text or ""
    if any(char in _VIETNAMESE_BASE_LETTERS for char in value):
        return True
    decomposed = unicodedata.normalize("NFD", value)
    for index, char in enumerate(decomposed):
        if char in _VIETNAMESE_COMBINING_MARKS:
            # A combining mark on a Latin base letter is a Vietnamese tone signal.
            base = decomposed[index - 1] if index > 0 else ""
            if base.isascii() and base.isalpha():
                return True
    return False


_VIETNAMESE_EXTRA_LETTERS = set("ÀÁÂÃÈÉÊÌÍÒÓÔÕÙÚÝàáâãèéêìíòóôõùúýĂăĐđĨĩŨũƠơƯư")

_COMMON_NON_ASCII_PUNCTUATION = set("“”‘’…–—₫")

_PINYIN_SYLLABLES = {
    "ai",
    "an",
    "ang",
    "ao",
    "ba",
    "bai",
    "ban",
    "bang",
    "bao",
    "bei",
    "ben",
    "beng",
    "bi",
    "bian",
    "biao",
    "bie",
    "bin",
    "bing",
    "bo",
    "bu",
    "ca",
    "cai",
    "can",
    "cang",
    "cao",
    "ce",
    "cen",
    "ceng",
    "cha",
    "chai",
    "chan",
    "chang",
    "chao",
    "che",
    "chen",
    "cheng",
    "chi",
    "chong",
    "chou",
    "chu",
    "chuai",
    "chuan",
    "chuang",
    "chui",
    "chun",
    "chuo",
    "ci",
    "cong",
    "cou",
    "cu",
    "cuan",
    "cui",
    "cun",
    "cuo",
    "da",
    "dai",
    "dan",
    "dang",
    "dao",
    "de",
    "dei",
    "den",
    "deng",
    "di",
    "dian",
    "diao",
    "die",
    "ding",
    "diu",
    "dong",
    "dou",
    "du",
    "duan",
    "dui",
    "dun",
    "duo",
    "e",
    "ei",
    "en",
    "er",
    "fa",
    "fan",
    "fang",
    "fei",
    "fen",
    "feng",
    "fo",
    "fou",
    "fu",
    "ga",
    "gai",
    "gan",
    "gang",
    "gao",
    "ge",
    "gei",
    "gen",
    "geng",
    "gong",
    "gou",
    "gu",
    "gua",
    "guai",
    "guan",
    "guang",
    "gui",
    "gun",
    "guo",
    "ha",
    "hai",
    "han",
    "hang",
    "hao",
    "he",
    "hei",
    "hen",
    "heng",
    "hong",
    "hou",
    "hu",
    "hua",
    "huai",
    "huan",
    "huang",
    "hui",
    "hun",
    "huo",
    "ji",
    "jia",
    "jian",
    "jiang",
    "jiao",
    "jie",
    "jin",
    "jing",
    "jiong",
    "jiu",
    "ju",
    "juan",
    "jue",
    "jun",
    "ka",
    "kai",
    "kan",
    "kang",
    "kao",
    "ke",
    "ken",
    "keng",
    "kong",
    "kou",
    "ku",
    "kua",
    "kuai",
    "kuan",
    "kuang",
    "kui",
    "kun",
    "kuo",
    "la",
    "lai",
    "lan",
    "lang",
    "lao",
    "le",
    "lei",
    "leng",
    "li",
    "lia",
    "lian",
    "liang",
    "liao",
    "lie",
    "lin",
    "ling",
    "liu",
    "lo",
    "long",
    "lou",
    "lu",
    "luan",
    "lue",
    "lun",
    "luo",
    "lv",
    "ma",
    "mai",
    "man",
    "mang",
    "mao",
    "me",
    "mei",
    "men",
    "meng",
    "mi",
    "mian",
    "miao",
    "mie",
    "min",
    "ming",
    "miu",
    "mo",
    "mou",
    "mu",
    "na",
    "nai",
    "nan",
    "nang",
    "nao",
    "ne",
    "nei",
    "nen",
    "neng",
    "ni",
    "nian",
    "niang",
    "niao",
    "nie",
    "nin",
    "ning",
    "niu",
    "nong",
    "nou",
    "nu",
    "nuan",
    "nue",
    "nuo",
    "nv",
    "o",
    "ou",
    "pa",
    "pai",
    "pan",
    "pang",
    "pao",
    "pei",
    "pen",
    "peng",
    "pi",
    "pian",
    "piao",
    "pie",
    "pin",
    "ping",
    "po",
    "pou",
    "pu",
    "qi",
    "qia",
    "qian",
    "qiang",
    "qiao",
    "qie",
    "qin",
    "qing",
    "qiong",
    "qiu",
    "qu",
    "quan",
    "que",
    "qun",
    "ran",
    "rang",
    "rao",
    "re",
    "ren",
    "reng",
    "ri",
    "rong",
    "rou",
    "ru",
    "ruan",
    "rui",
    "run",
    "ruo",
    "sa",
    "sai",
    "san",
    "sang",
    "sao",
    "se",
    "sen",
    "seng",
    "sha",
    "shai",
    "shan",
    "shang",
    "shao",
    "she",
    "shen",
    "sheng",
    "shi",
    "shou",
    "shu",
    "shua",
    "shuai",
    "shuan",
    "shuang",
    "shui",
    "shun",
    "shuo",
    "si",
    "song",
    "sou",
    "su",
    "suan",
    "sui",
    "sun",
    "suo",
    "ta",
    "tai",
    "tan",
    "tang",
    "tao",
    "te",
    "teng",
    "ti",
    "tian",
    "tiao",
    "tie",
    "ting",
    "tong",
    "tou",
    "tu",
    "tuan",
    "tui",
    "tun",
    "tuo",
    "wa",
    "wai",
    "wan",
    "wang",
    "wei",
    "wen",
    "weng",
    "wo",
    "wu",
    "xi",
    "xia",
    "xian",
    "xiang",
    "xiao",
    "xie",
    "xin",
    "xing",
    "xiong",
    "xiu",
    "xu",
    "xuan",
    "xue",
    "xun",
    "ya",
    "yan",
    "yang",
    "yao",
    "ye",
    "yi",
    "yin",
    "ying",
    "yo",
    "yong",
    "you",
    "yu",
    "yuan",
    "yue",
    "yun",
    "za",
    "zai",
    "zan",
    "zang",
    "zao",
    "ze",
    "zei",
    "zen",
    "zeng",
    "zha",
    "zhai",
    "zhan",
    "zhang",
    "zhao",
    "zhe",
    "zhen",
    "zheng",
    "zhi",
    "zhong",
    "zhou",
    "zhu",
    "zhua",
    "zhuai",
    "zhuan",
    "zhuang",
    "zhui",
    "zhun",
    "zhuo",
    "zi",
    "zong",
    "zou",
    "zu",
    "zuan",
    "zui",
    "zun",
    "zuo",
}

_AMBIGUOUS_ENGLISH_PINYIN = {
    "a",
    "an",
    "can",
    "do",
    "go",
    "he",
    "hi",
    "in",
    "is",
    "me",
    "no",
    "on",
    "so",
    "to",
    "we",
    "you",
}

_COMMON_PINYIN_PHRASES = {
    "bu bian yi",
    "chou ya tou",
    "dui ba",
    "gan ma",
    "lai ba",
    "li kai",
    "mei shi",
    "na hui lai",
    "ni lao gong",
    "ni men",
    "ni zai",
    "shen me",
    "shi shi",
    "shi wo",
    "wo jian",
    "wo men",
    "xiao ge",
    "xie xie",
    "you zen me le",
}

_LAUGHTER_VOCALIZATION_TOKENS = {
    "ha",
    "haha",
    "hahaha",
    "ahah",
    "ah",
    "ahh",
    "aah",
    "heh",
    "hehe",
    "hihi",
    "ho",
    "hoho",
    "huh",
    "hm",
    "hmm",
    "mm",
    "mmm",
    "uh",
    "um",
    "umm",
    "oh",
    "ooh",
    "oooh",
}


def looks_like_laughter_or_vocalization(text: str) -> bool:
    value = str(text or "").strip()
    if not value or contains_cjk(value):
        return False
    tokens = [token.casefold() for token in re.findall(r"[A-Za-z]+", value)]
    if not tokens or len(tokens) > 6:
        return False
    if all(token in _LAUGHTER_VOCALIZATION_TOKENS for token in tokens):
        return True
    compact = "".join(tokens)
    if re.fullmatch(r"(ha){1,8}h?", compact):
        return True
    if re.fullmatch(r"(he){1,8}h?", compact):
        return True
    return bool(re.fullmatch(r"(hi){1,8}h?", compact))


def looks_romanized_cjk_text(text: str) -> bool:
    value = str(text or "").strip()
    if not value or contains_cjk(value):
        return False
    if looks_like_laughter_or_vocalization(value):
        return False
    if _has_vietnamese_text_signal(value):
        return False
    tokens = [token.casefold() for token in re.findall(r"[A-Za-z]+", value)]
    if not tokens:
        return False
    if len(tokens) > 1:
        joined = " ".join(tokens)
        if any(phrase in joined for phrase in _COMMON_PINYIN_PHRASES):
            return True
    pinyin_count = sum(1 for token in tokens if token in _PINYIN_SYLLABLES)
    unambiguous_count = sum(
        1 for token in tokens if token in _PINYIN_SYLLABLES and token not in _AMBIGUOUS_ENGLISH_PINYIN
    )
    if len(tokens) >= 3 and pinyin_count / len(tokens) >= 0.58 and unambiguous_count >= 2:
        return True
    return len(tokens) >= 6 and pinyin_count / len(tokens) >= 0.55 and unambiguous_count >= 3


def _non_vietnamese_text_char_count(text: str) -> int:
    count = 0
    for char in unicodedata.normalize("NFC", text or ""):
        if char.isspace() or char.isascii():
            continue
        if char in _COMMON_NON_ASCII_PUNCTUATION:
            continue
        # Vietnamese letters/accented vowels are expected; only count truly foreign glyphs.
        if char in _VIETNAMESE_EXTRA_LETTERS or _has_vietnamese_text_signal(char):
            continue
        count += 1
    return count


def looks_garbled_translation(text: str) -> bool:
    value = str(text or "").strip()
    if not value:
        return True
    compact = re.sub(r"\s+", "", value)
    if not compact:
        return True
    if looks_like_laughter_or_vocalization(value):
        return False
    if contains_cjk(value):
        return False
    replacement_count = value.count("\ufffd")
    question_count = value.count("?")
    if replacement_count:
        return True
    if question_count >= 3 and question_count / max(1, len(compact)) >= 0.30:
        return True
    non_vietnamese_count = _non_vietnamese_text_char_count(value)
    if non_vietnamese_count >= 2 and non_vietnamese_count / max(1, len(compact)) >= 0.10:
        return True
    if looks_romanized_cjk_text(value):
        return True
    return not re.search(r"[0-9A-Za-zÀ-ỹ]", value)


def is_usable_translation(source_text: str, translated_text: str, target_lang: str) -> bool:
    target_code = normalize_language_code(target_lang)
    translated = str(translated_text or "").strip()
    if not translated:
        return False
    if target_code == "vi" and looks_garbled_translation(translated):
        return False
    if target_code == "vi" and contains_cjk(translated):
        return False
    if target_code == "vi" and looks_incomplete_vietnamese_translation(translated):
        return False
    if target_code == "vi" and _known_semantic_translation_issue(source_text, translated):
        return False
    source = " ".join(str(source_text or "").split()).casefold()
    candidate = " ".join(translated.split()).casefold()
    # Unusable if the model echoed back identical CJK source instead of translating.
    return not (source and source == candidate and contains_cjk(source))


def _fold_for_semantic_check(text: str) -> str:
    value = str(text or "").replace("đ", "d").replace("Đ", "D")
    value = unicodedata.normalize("NFKD", value)
    value = "".join(character for character in value if not unicodedata.combining(character))
    value = re.sub(r"\s+", " ", value)
    return value.strip().casefold()


# Each rule flags a known mistranslation: when the source contains ``source_marker``
# and the Vietnamese output (accent-folded) matches ``bad_pattern``, the translation
# is wrong. Kept as data so new traps can be added without touching control flow.
_KNOWN_SEMANTIC_TRANSLATION_RULES: tuple[tuple[str, str], ...] = (
    ("had my back", r"\bco lung\b"),
    ("covering for", r"\btim kiem\b"),
    ("\u4e0d\u8ba4\u8d26", r"\btinh toan\b"),
    ("\u8d4c\u72d7", r"\b(con cho|nguoi hay danh cuoc)\b"),
    ("\u73a9\u9c81\u54e5", r"\b(choi voi|lo ge|lo ghe|rogo)\b"),
    ("\u9c81\u54e5", r"\b(lo ge|lo ghe|rogo)\b"),
    ("\u4e4c\u9c81\u9c81", r"\b(oc lu lu|oc lulu)\b"),
    ("\u7edc\u816e\u80e1", r"\b(tiger|lese tiger|con ho|small glasses|nho mat kinh)\b"),
)


def _known_semantic_translation_issue(source_text: str, translated_text: str) -> bool:
    # English markers are matched case-insensitively; CJK markers are literal.
    source_cased = str(source_text or "")
    source_lower = source_cased.casefold()
    folded = _fold_for_semantic_check(translated_text)

    def _source_contains(marker: str) -> bool:
        return marker in source_lower if marker.isascii() else marker in source_cased

    return any(
        _source_contains(marker) and re.search(bad_pattern, folded)
        for marker, bad_pattern in _KNOWN_SEMANTIC_TRANSLATION_RULES
    )


def looks_incomplete_vietnamese_translation(text: str) -> bool:
    value = " ".join(str(text or "").replace("\n", " ").split()).strip()
    if not value:
        return True
    folded = unicodedata.normalize("NFD", value)
    folded = folded.replace("đ", "d").replace("Đ", "D")
    folded = "".join(char for char in folded if unicodedata.category(char) != "Mn").casefold()
    words = re.findall(r"[0-9a-z]+", folded)
    if not words:
        return True
    last = words[-1].strip(".,!?;:")
    dangling = {
        "va",
        "voi",
        "vi",
        "la",
        "cua",
        "de",
        "vao",
        "ra",
        "dang",
        "se",
        "da",
        "bi",
        "duoc",
        "nhung",
        "neu",
        "mot",
        "nguoi",
        "co",
        "anh",
        "em",
        "toi",
        "ban",
        "quan",
        "muon",
    }
    if len(words) > 1 and last in dangling:
        return True
    bad_endings = (
        r"\bthat su quan$",
        r"\bquan tam den$",
        r"\bmuon mot$",
        r"\bla mot$",
        r"\bco ay la$",
        r"\banh ay la$",
    )
    return any(re.search(pattern, folded) for pattern in bad_endings)


def chunked(items: list[Any], size: int) -> Iterable[list[Any]]:
    safe_size = max(1, size)
    for index in range(0, len(items), safe_size):
        yield items[index : index + safe_size]


def emit_progress(callback: ProgressCallback | None, progress: TranslationProgress) -> None:
    if callback is None:
        return
    try:
        callback(progress)
    except TypeError:
        callback(progress.done, progress.total)


def lines_per_minute(done: int, started: float) -> float:
    elapsed = max(0.001, time.monotonic() - started)
    return done / elapsed * 60.0


def parse_json_segments_response(text: str, fallback_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    entries = extract_structured_translation_entries(text)
    if not entries:
        return _fallback_translated_items(fallback_items)
    by_index = {entry["index"]: entry for entry in entries if str(entry.get("translation") or "").strip()}
    output: list[dict[str, Any]] = []
    for fallback in fallback_items:
        updated = dict(fallback)
        try:
            index = int(updated.get("index"))
        except (TypeError, ValueError):
            index = len(output) + 1
        entry = by_index.get(index)
        if entry:
            updated["translation"] = str(entry.get("translation") or "")
            if "full_vi" in entry:
                updated["full_vi"] = entry["full_vi"]
            if "anchors_preserved" in entry:
                updated["anchors_preserved"] = list(entry.get("anchors_preserved") or [])
            if "dropped" in entry:
                updated["dropped"] = list(entry.get("dropped") or [])
            if "needs_review" in entry:
                updated["needs_review"] = bool(entry.get("needs_review"))
            if "reason" in entry:
                updated["reason"] = str(entry.get("reason") or "")
        else:
            updated["translation"] = str(updated.get("text") or "")
        output.append(updated)
    return output


def strip_json_fence(text: str) -> str:
    cleaned = (text or "").strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, re.DOTALL | re.IGNORECASE)
    if fence:
        return fence.group(1).strip()
    fenced_block = re.search(r"```(?:json)?\s*(.*?)\s*```", cleaned, re.DOTALL | re.IGNORECASE)
    if fenced_block:
        cleaned = fenced_block.group(1).strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        return cleaned
    if cleaned.startswith("{") and cleaned.endswith("}"):
        return cleaned
    decoder = json.JSONDecoder()
    for offset, char in enumerate(cleaned):
        if char not in "[{":
            continue
        try:
            _value, end = decoder.raw_decode(cleaned[offset:])
        except json.JSONDecodeError:
            continue
        return cleaned[offset : offset + end].strip()
    return cleaned


def extract_structured_translation_entries(payload: str | dict[str, Any] | list[Any]) -> list[dict[str, Any]]:
    if isinstance(payload, str):
        cleaned = strip_json_fence(payload)
        try:
            payload = json.loads(cleaned)
        except json.JSONDecodeError:
            return []
    if isinstance(payload, dict):
        payload = (
            payload.get("segments") if isinstance(payload.get("segments"), list) else payload.get("blocks", payload)
        )
    if not isinstance(payload, list):
        return []
    entries: list[dict[str, Any]] = []
    for fallback, item in enumerate(payload, start=1):
        if not isinstance(item, dict):
            continue
        try:
            index = int(item.get("index", item.get("id", fallback)))
        except (TypeError, ValueError):
            index = fallback
        translation = str(
            item.get("full_vi")
            or item.get("translation")
            or item.get("text_vi")
            or item.get("vi")
            or item.get("text")
            or ""
        ).strip()
        if not translation:
            continue
        entries.append(
            {
                "index": index,
                "id": str(item.get("id", index)),
                "translation": translation,
                "full_vi": str(item.get("full_vi") or translation).strip(),
                "anchors_preserved": list(item.get("anchors_preserved") or []),
                "dropped": list(item.get("dropped") or []),
                "needs_review": bool(item.get("needs_review", False)),
                "reason": str(item.get("reason") or "").strip(),
            }
        )
    return entries


CHINESE_GAME_TRANSLATION_GUIDANCE = (
    "Chinese/game subtitle guidance:\n"
    "- do not translate each subtitle line in isolation; read neighboring lines and mentally reconnect meaning across a line break, while keeping every original index in the output.\n"
    "- If a Chinese phrase is split across subtitles, do not turn the first half into an independent sentence. Example: 'ni xihuan du... bu' + 'wan le ma?' means roughly 'just say you like gambling/gacha, isn't that enough?'.\n"
    "- Game terms: gan yuan = operator/agent/character; wan Lu Ge = play/use/main the character Lu Ge, not 'play with Lu Ge'.\n"
    "- Preserve Chinese game names by pinyin or known romanized spelling, not Sino-Vietnamese. 鲁哥 = Lu Ge/anh Lu, never 'Lo Ge', 'Lo Ghe', 'Rogo', or 'Lỗ Gê'. 乌鲁鲁 = Uluulu/Ululu/Wululu, never 'Oc Lu Lu' or 'Ốc Lu Lu'.\n"
    "- Slang: du gou = gambler/gacha addict/person who likes risky pulls; translate naturally as 'thich do den', 'nghien co bac', 'ten nghien co bac', or similar. Never translate it literally as dog or 'con co bac'.\n"
    "- OCR/ASR trap: xiao yanjing jia luosaihu / 小眼镜加络腮胡 = small glasses plus sideburn beard / kinh nho va rau quai non. Do not output 'nho mat kinh', 'Small Glasses', 'Lese Tiger', or 'Tiger'.\n"
    "- English idiom traps: 'had my back' = supported/stood by/protected me, not 'had/có lưng'; 'covering for someone' = bao che/che giau/nhan thay, not tim kiem.\n"
    "- For Vietnamese subtitles, prefer natural game dialogue over stiff word-by-word translation, but preserve who does what to whom.\n"
)

HARD_SUBTITLE_LOCALIZATION_GUIDANCE = (
    "Hard subtitle/OCR localization guidance:\n"
    "- Dịch subtitle cứng trên màn hình sang tiếng Việt tự nhiên, ngắn, đúng ngữ cảnh cảm xúc.\n"
    "- Không dịch theo từng chữ nếu câu OCR bị vụn; hãy viết lại thành câu Việt dễ nghe.\n"
    "- Giữ mỗi câu đủ ngắn để đọc/lồng tiếng trong thời lượng gốc.\n"
    "- Nếu source STT ít hoặc sai nghĩa so với chữ trên màn hình, ưu tiên chữ OCR/caption trên màn hình làm nguồn chính.\n"
)


def build_subtitle_translation_prompt(
    items: list[dict[str, Any]],
    source_lang: str,
    target_lang: str,
    *,
    smooth_vietnamese: bool = False,
    video_context: str = "",
) -> str:
    task = "Translate these subtitle lines."
    if (
        normalize_language_code(source_lang) == normalize_language_code(target_lang)
        and normalize_language_code(target_lang) == "vi"
    ):
        task = "Polish these Vietnamese subtitle lines."
    mode_label = _first_non_empty_item_value(items, ("rewrite_mode", "translation_mode", "mode"))
    length_policy = _first_non_empty_item_value(items, ("length_policy", "subtitle_length_policy"))
    rules = [
        "Return JSON only.",
        "Keep every index unchanged. Do not merge, remove, reorder, or duplicate lines.",
        "Do not translate word-by-word. First infer the intended meaning from the whole video context, then write natural subtitle dialogue.",
        "Translate the requested text fields only. Use context fields only to resolve meaning, pronouns, names, and ambiguous ASR.",
        "Preserve names, numbers, facts, speaker intent, emotional tone, and timestamp granularity.",
        "Do not summarize, censor, add commentary, invent details, or change who does what to whom.",
        "Keep each line concise for subtitles, but never drop the core meaning only to make it shorter.",
        "If the source text looks like imperfect ASR/OCR, infer conservatively from the full video context before translating.",
        "If a word looks like a broken ASR proper noun or term, keep it consistent or romanize it; do not turn it into a random literal phrase.",
        CHINESE_GAME_TRANSLATION_GUIDANCE,
    ]
    if normalize_language_code(target_lang) == "vi":
        rules.append(
            'Output JSON as an array or {"segments": [...]} where each item is '
            '{"id":"<same as input index>","full_vi":"...","anchors_preserved":[...],'
            '"dropped":[...],"needs_review":false,"reason":"..."}.'
        )
        rules.append(
            "Output Vietnamese in Latin script; do not leave Chinese/Japanese/Korean characters except unavoidable proper nouns."
        )
        rules.append(HARD_SUBTITLE_LOCALIZATION_GUIDANCE)
        rules.append(
            "Preserve semantic anchors: subject, action, object, named entities, numbers, time, negation, question, command, and punchline. "
            "Do not drop action/object to make a line shorter; e.g. keep 'hold my poodle' as giữ poodle and keep 'Santa's coming' as Noel/Santa tới."
        )
        rules.append(
            "Always keep who, does what, to whom/what, named entities, numbers/time, negation, questions/commands, and punchline."
        )
        rules.append("Only drop filler like yo, okay, uh, ah, or meaningless repetition.")
        rules.append("Do not drop action/object just to make the line shorter.")
        rules.append("Example: 'I need to speak to Liz' must still keep needing to speak/meet Liz.")
        rules.append(
            "Write Vietnamese that sounds like a human subtitle/voice-over line: short, spoken, natural, and clear. "
            "Avoid stiff machine-translation phrasing, Sino-Vietnamese over-literal names, and unexplained English labels."
        )
        rules.append(
            "Keep character references consistent across all segments: if the same person is a boy/girl/man/woman, "
            "use one natural Vietnamese form such as 'cậu bé', 'cô bé', 'người đàn ông', or 'người phụ nữ'; "
            "do not randomly switch between 'ông', 'anh ta', 'anh ấy', 'nó', and the character noun."
        )
        rules.append(
            "If source text is Mandarin pinyin/romanized Chinese, translate the meaning into Vietnamese; "
            "do not leave pinyin such as 'Ni Zai Jin Lai Ba' or 'Xie Xie' unless it is clearly a person's name."
        )
        if smooth_vietnamese:
            rules.append("Make Vietnamese natural, but do not change the original meaning.")
    context_block = ""
    if str(video_context or "").strip():
        context_block = (
            "\nFull video context for meaning only; do not translate this block directly:\n"
            + str(video_context).strip()
            + "\n"
        )
    return (
        f"{task}\n"
        f"Source language: {source_lang or 'auto'}\n"
        f"Target language: {target_lang}\n"
        + (f"Mode: {mode_label}\n" if mode_label else "")
        + (f"Length policy: {length_policy}\n" if length_policy else "")
        + "\n".join(f"- {rule}" for rule in rules)
        + context_block
        + "\nSegments: "
        + json.dumps(items, ensure_ascii=False)
    )


def _first_non_empty_item_value(items: list[dict[str, Any]], keys: tuple[str, ...]) -> str:
    for item in items:
        if not isinstance(item, dict):
            continue
        for key in keys:
            value = str(item.get(key) or "").strip()
            if value:
                return value
    return ""


def smooth_vietnamese_text(text: str) -> str:
    value = " ".join(str(text or "").split())
    value = re.sub(r"\s+([,.!?;:%])", r"\1", value)
    value = re.sub(r"([(\[])\s+", r"\1", value)
    value = re.sub(r"\s+([)\]])", r"\1", value)
    if value:
        value = value[0].upper() + value[1:]
    return value


def smooth_vietnamese_texts(texts: list[str]) -> list[str]:
    return [smooth_vietnamese_text(text) for text in texts]


def stabilize_vietnamese_subtitle_pronouns(source_texts: list[str], translated_texts: list[str]) -> list[str]:
    actor = _infer_primary_vietnamese_actor(source_texts)
    if not actor:
        return list(translated_texts)
    return [_stabilize_vietnamese_pronouns(text, actor) for text in translated_texts]


def _infer_primary_vietnamese_actor(source_texts: list[str]) -> str:
    source = " ".join(str(text or "") for text in source_texts).casefold()
    if not source.strip():
        return ""
    boy_score = _term_score(source, ("boy", "little boy", "kid", "child", "son", "cậu bé", "cau be"))
    girl_score = _term_score(source, ("girl", "little girl", "daughter", "cô bé", "co be"))
    if boy_score >= 1 and boy_score >= girl_score:
        return "cậu bé"
    if girl_score >= 1 and girl_score > boy_score:
        return "cô bé"
    return ""


def _term_score(source: str, terms: tuple[str, ...]) -> int:
    score = 0
    for term in terms:
        if re.search(rf"(?<![A-Za-z]){re.escape(term)}(?![A-Za-z])", source):
            score += 1
    return score


def _stabilize_vietnamese_pronouns(text: str, actor: str) -> str:
    value = str(text or "")
    if not value.strip():
        return value
    possessive_actor = actor
    replacements = [
        (r"\bmẹ\s+(?:của\s+)?(?:anh ấy|anh ta|anh|ông ấy|ông ta|ông|cậu ta|nó)\b", f"mẹ {possessive_actor}"),
        (r"\b(của|cho|với|tới|đến)\s+(?:anh ấy|anh ta|anh|ông ấy|ông ta|ông|cậu ta)\b", rf"\1 {possessive_actor}"),
        (r"\b(?:anh chàng|anh ấy|anh ta|ông ấy|ông ta|cậu ta)\b", actor),
        (r"\b(?:ông|anh|hắn)\b", actor),
    ]
    if actor == "cô bé":
        replacements.extend(
            [
                (r"\bmẹ\s+(?:của\s+)?(?:cô ấy|cô ta|cô|chị ấy|chị ta|chị)\b", f"mẹ {possessive_actor}"),
                (r"\b(của|cho|với|tới|đến)\s+(?:cô ấy|cô ta|cô|chị ấy|chị ta|chị)\b", rf"\1 {possessive_actor}"),
                (r"\b(?:cô ấy|cô ta|chị ấy|chị ta)\b", actor),
            ]
        )
    for pattern, replacement in replacements:
        value = re.sub(
            pattern,
            lambda match, repl=replacement: _case_like(match.group(0), match.expand(repl)),
            value,
            flags=re.IGNORECASE,
        )
    value = _stabilize_subject_no(value, actor)
    return value


def _case_like(original: str, replacement: str) -> str:
    if original[:1].isupper():
        return replacement[:1].upper() + replacement[1:]
    return replacement


def _stabilize_subject_no(text: str, actor: str) -> str:
    human_action = (
        "cúi",
        "chạm",
        "chạy",
        "đi",
        "đến",
        "kêu",
        "la",
        "nhìn",
        "nghĩ",
        "nói",
        "hỏi",
        "quay",
        "rời",
        "thấy",
        "muốn",
        "xuất hiện",
    )
    action_pattern = "|".join(re.escape(item) for item in human_action)
    value = re.sub(
        rf"(^|[.!?]\s+)(nó)(\s+(?:{action_pattern})\b)",
        lambda match: f"{match.group(1)}{_case_like(match.group(2), actor)}{match.group(3)}",
        text,
        flags=re.IGNORECASE,
    )
    value = re.sub(
        rf"\b(thì)\s+nó(\s+(?:{action_pattern})\b)",
        lambda match: f"{match.group(1)} {_case_like(match.group(0).split()[1], actor)}{match.group(2)}",
        value,
        flags=re.IGNORECASE,
    )
    return value


def _fallback_translated_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for item in items:
        updated = dict(item)
        updated["translation"] = str(item.get("text") or "")
        output.append(updated)
    return output
