"""Language controller and persistence wiring.

File: app/ui/i18n/controller.py
Purpose: Wrap the :mod:`app.core.i18n` module-level language state with a
    Qt-friendly controller that emits a change signal and optionally persists
    the user's language preference through a callback (wired to the
    :class:`~app.core.settings.SettingsManager` in ``app.main``).

This mirrors :class:`~app.ui.theme.controller.ThemeController`: views connect to
:attr:`language_changed` and call ``retranslate_ui`` to rebuild their visible
text in the newly selected language.

Author: NewsFlow AI Team
Date: 2026-06-01
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject, Signal

from app_newsflow_legacy.core.i18n import (
    DEFAULT_LANGUAGE,
    LANG_EN,
    LANG_VI,
    SUPPORTED_LANGUAGES,
    current_language,
    reload_translations,
    set_language,
)

# Callback receiving the new language code to persist it (e.g. to settings).
LanguagePersister = Callable[[str], None]


class I18nController(QObject):
    """Apply, toggle, and persist the application language.

    The controller delegates the actual language switch to :mod:`app.core.i18n`,
    emits :attr:`language_changed` so views can re-translate their widgets, and
    forwards the new language code to an optional persistence callback.
    """

    #: Emitted with the new language code after a language has been applied.
    language_changed = Signal(str)

    def __init__(
        self,
        persister: LanguagePersister | None = None,
        parent: QObject | None = None,
    ) -> None:
        """Initialize the controller.

        Args:
            persister: Optional callback receiving the new language code to
                persist it. Persistence failures are intentionally not raised to
                the UI; the caller's callback handles its own errors.
            parent: Optional Qt parent.
        """
        super().__init__(parent)
        self._persister = persister

    @property
    def current_language(self) -> str:
        """Return the currently active language code."""
        return current_language()

    def set_persister(self, persister: LanguagePersister | None) -> None:
        """Install (or clear) the callback that persists the language code.

        Args:
            persister: Callback receiving the new language code, or None to clear.
        """
        self._persister = persister

    def apply(self, lang_code: str, *, persist: bool = True) -> str:
        """Apply a language by code and notify listeners.

        Args:
            lang_code: Language identifier (``"en"`` or ``"vi"``).
            persist: When True, forward the applied language to the persister.

        Returns:
            The language code actually applied.
        """
        reload_translations()
        set_language(lang_code)
        applied = current_language()
        self.language_changed.emit(applied)
        if persist and self._persister is not None:
            self._persister(applied)
        return applied

    def toggle(self) -> str:
        """Switch between English and Vietnamese.

        Returns:
            The newly applied language code.
        """
        current = current_language()
        nxt = LANG_VI if current == LANG_EN else LANG_EN
        from app_newsflow_legacy.core.logging import get_logger
        logger = get_logger(__name__)
        logger.info("DEBUG: Toggle from %r to %r", current, nxt)
        return self.apply(nxt)

    @staticmethod
    def supported_languages() -> tuple[str, ...]:
        """Return the supported language codes."""
        return SUPPORTED_LANGUAGES

    @staticmethod
    def default_language() -> str:
        """Return the default language code."""
        return DEFAULT_LANGUAGE
