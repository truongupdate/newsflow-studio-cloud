"""Theme controller and active-palette state.

File: app/ui/theme/controller.py
Purpose: Wrap the :class:`ThemeEngine` with a Qt-friendly controller that emits a
    change signal, tracks the active :class:`Palette` for custom-painted widgets,
    and optionally persists the user's preference through a callback (wired to the
    :class:`~app.core.settings.SettingsManager` in ``app.main``).

This module is *new* code layered on top of the read-only ``engine.py`` and
``palette.py``; it does not modify their public API.

Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject, Signal

from app_newsflow_legacy.core.constants import DEFAULT_THEME
from app_newsflow_legacy.ui.theme.engine import ThemeEngine
from app_newsflow_legacy.ui.theme.palette import Palette, get_palette

# Module-level "currently applied" palette so custom-painted widgets (Spinner,
# SkeletonLoader, Sidebar) can source colors from the theme engine instead of
# hardcoding hex values. It is updated whenever a theme is applied through a
# ThemeController.
_active_palette: Palette = get_palette(DEFAULT_THEME)


def current_palette() -> Palette:
    """Return the palette of the most recently applied theme.

    Custom-painted widgets call this at paint time so they repaint with the
    correct colors after a theme toggle.

    Returns:
        The active :class:`Palette` (defaults to the dark palette before any
        theme has been applied).
    """
    return _active_palette


def set_active_palette(palette: Palette) -> None:
    """Record the palette that is currently applied to the application.

    Args:
        palette: The palette that has just been applied.
    """
    global _active_palette
    _active_palette = palette


# A callback invoked with the new theme name whenever the theme changes, used to
# persist the preference (e.g. through the settings manager).
ThemePersister = Callable[[str], None]


class ThemeController(QObject):
    """Apply, toggle, and persist the application theme.

    The controller delegates the actual stylesheet work to a :class:`ThemeEngine`,
    keeps the module-level active palette in sync (including per-component color
    overrides from the Theme Editor), emits :attr:`theme_changed` for widgets
    that need to refresh palette-derived styling, and forwards the new theme name
    to an optional persistence callback.
    """

    #: Emitted with the new theme name after a theme has been applied.
    theme_changed = Signal(str)

    def __init__(
        self,
        engine: ThemeEngine,
        persister: ThemePersister | None = None,
        parent: QObject | None = None,
    ) -> None:
        """Initialize the controller.

        Args:
            engine: The theme engine that renders and applies stylesheets.
            persister: Optional callback receiving the new theme name to persist
                it. Persistence failures are intentionally not raised to the UI;
                the caller's callback is expected to handle its own errors.
            parent: Optional Qt parent.
        """
        super().__init__(parent)
        self._engine = engine
        self._persister = persister
        set_active_palette(engine.effective_palette())

    @property
    def current_theme(self) -> str:
        """Return the name of the currently applied theme."""
        return self._engine.current_theme

    @property
    def engine(self) -> ThemeEngine:
        """Return the underlying theme engine (for override management)."""
        return self._engine

    def set_persister(self, persister: ThemePersister | None) -> None:
        """Install (or clear) the callback that persists the theme name.

        Args:
            persister: Callback receiving the new theme name, or None to clear.
        """
        self._persister = persister

    def apply(self, theme_name: str, *, persist: bool = True) -> str:
        """Apply a theme by name and notify listeners.

        Args:
            theme_name: Theme identifier (``"dark"`` or ``"light"``).
            persist: When True, forward the applied theme to the persister.

        Returns:
            The name of the theme actually applied.
        """
        applied = self._engine.apply(theme_name)
        set_active_palette(self._engine.effective_palette(applied))
        self.theme_changed.emit(applied)
        if persist and self._persister is not None:
            self._persister(applied)
        return applied

    def toggle(self) -> str:
        """Switch between dark and light themes.

        Returns:
            The name of the newly applied theme.
        """
        next_theme = self._engine.toggle()
        set_active_palette(self._engine.effective_palette(next_theme))
        self.theme_changed.emit(next_theme)
        if self._persister is not None:
            self._persister(next_theme)
        return next_theme

    def apply_overrides(
        self, theme_name: str, overrides: dict[str, str], *, reapply: bool = True
    ) -> None:
        """Register per-component color overrides for a theme and re-render.

        Args:
            theme_name: The theme the overrides belong to.
            overrides: Mapping of palette field name to a CSS color string. An
                empty mapping clears the theme's overrides.
            reapply: When True and the edited theme is currently shown,
                re-apply the stylesheet so the change is visible immediately.
        """
        self._engine.set_overrides(theme_name, overrides)
        if reapply and self.current_theme == get_palette(theme_name).name:
            self._engine.reapply()
            set_active_palette(self._engine.effective_palette())
            self.theme_changed.emit(self.current_theme)

    def overrides_for(self, theme_name: str | None = None) -> dict[str, str]:
        """Return a copy of the registered overrides for a theme.

        Args:
            theme_name: Theme identifier; defaults to the current theme.

        Returns:
            A copy of the theme's override mapping (empty when none).
        """
        return self._engine.overrides_for(theme_name)

    def effective_palette(self, theme_name: str | None = None) -> Palette:
        """Return the palette for a theme with overrides merged in.

        Args:
            theme_name: Theme identifier; defaults to the current theme.

        Returns:
            The merged :class:`Palette`.
        """
        return self._engine.effective_palette(theme_name)
