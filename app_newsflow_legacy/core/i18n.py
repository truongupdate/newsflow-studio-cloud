# -*- coding: utf-8 -*-
"""Internationalization (i18n) support.

File: app/core/i18n.py
Purpose: Provide runtime language switching (English / Vietnamese) with a
    simple key-based translation API. Translations are loaded from JSON files
    in ``app/locales/`` and cached in memory. The active language is tracked
    globally so widgets can call :func:`tr` at paint/layout time without
    passing a context object.
Author: NewsFlow AI Team
Date: 2026-06-01
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app_newsflow_legacy.core.logging import get_logger

logger = get_logger(__name__)

# Supported language codes.
LANG_EN = "en"
LANG_VI = "vi"
SUPPORTED_LANGUAGES = (LANG_EN, LANG_VI)
DEFAULT_LANGUAGE = LANG_EN

# Human-readable names shown in the UI language switcher.
LANGUAGE_NAMES: dict[str, str] = {
    LANG_EN: "English",
    LANG_VI: "Tiếng Việt",
}

# Module-level active language, updated by set_language().
_active_language: str = DEFAULT_LANGUAGE

# In-memory translation cache: {lang_code: {key: translated_string}}.
_translations: dict[str, dict[str, str]] = {}

# Path to the locales directory (sibling to app/core).
_LOCALES_DIR = Path(__file__).parent.parent / "locales"


def current_language() -> str:
    """Return the currently active language code.

    Returns:
        The active language code (e.g. ``"en"`` or ``"vi"``).
    """
    return _active_language


def set_language(lang_code: str) -> None:
    """Set the active language and load its translations if not cached.

    Args:
        lang_code: The language code to activate (e.g. ``"en"`` or ``"vi"``).
            Falls back to :data:`DEFAULT_LANGUAGE` if unsupported.
    """
    global _active_language
    if lang_code not in SUPPORTED_LANGUAGES:
        logger.warning(
            "Unsupported language %r; falling back to %s", lang_code, DEFAULT_LANGUAGE
        )
        lang_code = DEFAULT_LANGUAGE
    _active_language = lang_code
    if lang_code not in _translations:
        _load_translations(lang_code)
    logger.info("Active language set to %s", lang_code)


def _load_translations(lang_code: str) -> None:
    """Load translations for a language from its JSON file.

    Args:
        lang_code: The language code to load.
    """
    path = _LOCALES_DIR / f"{lang_code}.json"
    if not path.exists():
        logger.warning("Translation file not found: %s", path)
        _translations[lang_code] = {}
        return
    try:
        with path.open("r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
        flat = _flatten_dict(data)
        _translations[lang_code] = flat
        logger.info("Loaded %d translations for %s", len(flat), lang_code)
    except (OSError, ValueError) as exc:
        logger.error("Failed to load translations for %s: %s", lang_code, exc)
        _translations[lang_code] = {}


def _flatten_dict(data: dict[str, Any], parent_key: str = "") -> dict[str, str]:
    """Flatten a nested dict into dot-separated keys.

    Args:
        data: The nested dictionary.
        parent_key: The parent key prefix (used in recursion).

    Returns:
        A flat dictionary with dot-separated keys (e.g. ``{"a.b": "value"}``).
    """
    items: list[tuple[str, str]] = []
    for key, value in data.items():
        new_key = f"{parent_key}.{key}" if parent_key else key
        if isinstance(value, dict):
            items.extend(_flatten_dict(value, new_key).items())
        else:
            items.append((new_key, str(value)))
    return dict(items)


def tr(key: str, **kwargs: Any) -> str:
    """Translate a key into the active language.

    Args:
        key: The translation key (e.g. ``"sidebar.dashboard"``).
        **kwargs: Optional ``str.format`` arguments for the translated string.

    Returns:
        The translated string, or the key itself if no translation is found.
    """
    lang_dict = _translations.get(_active_language, {})
    text = lang_dict.get(key)
    if text is None:
        # Fallback to English when the key is missing in the active language.
        if _active_language != DEFAULT_LANGUAGE:
            text = _translations.get(DEFAULT_LANGUAGE, {}).get(key)
        if text is None:
            logger.debug("Missing translation key: %s", key)
            return key
    if not kwargs:
        return text
    try:
        return text.format(**kwargs)
    except (KeyError, IndexError) as exc:
        logger.warning("Format error in translation %r: %s", key, exc)
        return text


def reload_translations() -> None:
    """Reload all cached translations from disk.

    Useful during development or when locale files are updated at runtime.
    """
    _translations.clear()
    for lang_code in SUPPORTED_LANGUAGES:
        _load_translations(lang_code)
    logger.info("Reloaded all translations")


# Load the default language on module import.
set_language(DEFAULT_LANGUAGE)
