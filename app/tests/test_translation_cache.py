from __future__ import annotations

import concurrent.futures

from app.providers.translation_base import TranslationCache


def test_translation_cache_roundtrip(tmp_path):
    cache = TranslationCache(tmp_path / "cache.sqlite3")
    assert cache.get("gemini", "en", "vi", "hello") is None

    cache.set("gemini", "en", "vi", "hello", "xin chao")
    assert cache.get("gemini", "en", "vi", "hello") == "xin chao"


def test_translation_cache_normalizes_whitespace_in_key(tmp_path):
    cache = TranslationCache(tmp_path / "cache.sqlite3")
    cache.set("gemini", "en", "vi", "hello   world", "xin chao the gioi")
    # Internal whitespace is collapsed for the cache key, so a re-spaced query hits.
    assert cache.get("gemini", "en", "vi", "hello world") == "xin chao the gioi"


def test_translation_cache_disabled_is_noop(tmp_path):
    cache = TranslationCache(tmp_path / "cache.sqlite3", enabled=False)
    cache.set("gemini", "en", "vi", "hello", "xin chao")
    assert cache.get("gemini", "en", "vi", "hello") is None


def test_translation_cache_is_thread_safe(tmp_path):
    """A shared cache must survive concurrent access from worker threads.

    Reproduces the production setup where translation runs inside FunctionWorker
    threads sharing one cache instance. Without check_same_thread=False + a lock
    this raised sqlite3.ProgrammingError / "database is locked".
    """
    cache = TranslationCache(tmp_path / "cache.sqlite3")

    def work(index: int) -> str | None:
        key = f"line-{index % 20}"
        cache.set("gemini", "en", "vi", key, f"vi-{key}")
        return cache.get("gemini", "en", "vi", key)

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(work, range(200)))

    assert all(value and value.startswith("vi-line-") for value in results)
    # Spot-check persistence after the concurrent storm.
    assert cache.get("gemini", "en", "vi", "line-0") == "vi-line-0"
