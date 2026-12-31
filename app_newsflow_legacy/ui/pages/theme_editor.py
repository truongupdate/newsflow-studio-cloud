"""Theme Editor page (Theme Manager).

File: app/ui/pages/theme_editor.py
Purpose: Let the operator recolor each UI component (Sidebar, Topbar, Table
    Header, Selected Row, Buttons, Cards, Status labels, ...) in real time and
    persist the customization to SQLite. The editor groups the editable palette
    colors, renders a :class:`ColorSwatch` per color, applies edits immediately
    through the :class:`ThemeController` (live preview), and saves a per-theme
    JSON override blob via the :class:`SettingsManager`.

Design:
    The page is a pure view over the theme system. It reads the editable color
    catalog from :mod:`app.ui.theme.palette`, applies overrides through the
    injected :class:`ThemeController` (which owns the engine), and persists them
    on a background worker through the :class:`SettingsManager`. It never touches
    QSS or the database directly.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app_newsflow_legacy.core.constants import THEME_DARK, THEME_LIGHT, theme_overrides_key
from app_newsflow_legacy.core.i18n import tr
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.core.settings import SettingsManager
from app_newsflow_legacy.ui.pages.base_page import BasePage
from app_newsflow_legacy.ui.theme.controller import ThemeController
from app_newsflow_legacy.ui.theme.palette import (
    PALETTE_FIELDS,
    PaletteField,
    get_palette,
    palette_fields_by_group,
)
from app_newsflow_legacy.ui.widgets.color_swatch import ColorSwatch

logger = get_logger(__name__)

# Human-readable labels for the themes offered in the selector.
_THEME_LABELS: tuple[tuple[str, str], ...] = (
    (THEME_DARK, "Dark"),
    (THEME_LIGHT, "Light"),
)


class ThemeEditorPage(BasePage):
    """Per-component color editor with live preview and SQLite persistence.

    Constructed with optional :class:`ThemeController` and
    :class:`SettingsManager`. Without a controller the editor renders read-only
    (placeholder-friendly for tests); without a settings manager edits still
    preview live but the Save action is disabled.
    """

    #: Emitted with a status message suitable for a toast.
    status_message = Signal(str)

    def __init__(
        self,
        *,
        theme_controller: ThemeController | None = None,
        settings_manager: SettingsManager | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """Initialize the theme editor page.

        Args:
            theme_controller: Applies live color overrides; optional.
            settings_manager: Persists/loads per-theme overrides; optional.
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self._theme = theme_controller
        self._settings = settings_manager
        self._workers: list[Any] = []
        self._swatches: dict[str, ColorSwatch] = {}
        # Working (unsaved) overrides for the theme currently being edited.
        self._draft: dict[str, str] = {}
        self._edited_theme = (
            theme_controller.current_theme if theme_controller else THEME_DARK
        )
        self._build_ui()
        self._set_actions_enabled(self._theme is not None)

    # --- Construction --------------------------------------------------------

    def _build_ui(self) -> None:
        """Construct the static widget tree."""
        self._build_toolbar()
        self._build_swatch_groups()

    def _build_toolbar(self) -> None:
        """Build the heading, theme selector, and action buttons."""
        row = QHBoxLayout()
        self._heading = QLabel(tr("theme_editor.title"))
        self._heading.setObjectName("PageTitle")
        row.addWidget(self._heading)
        row.addStretch(1)

        self._lbl_theme = QLabel(tr("theme_editor.theme"))
        row.addWidget(self._lbl_theme)
        self.theme_combo = QComboBox()
        for name, label in _THEME_LABELS:
            self.theme_combo.addItem(label, name)
        self._select_combo(self._edited_theme)
        self.theme_combo.currentIndexChanged.connect(self._on_theme_selected)
        row.addWidget(self.theme_combo)

        self.save_button = QPushButton(tr("theme_editor.save"))
        self.save_button.setObjectName("Primary")
        self.save_button.clicked.connect(self.save)
        row.addWidget(self.save_button)

        self.reset_button = QPushButton(tr("theme_editor.reset_default"))
        self.reset_button.setObjectName("Ghost")
        self.reset_button.clicked.connect(self.reset_to_default)
        row.addWidget(self.reset_button)

        self.content_layout.addLayout(row)

        self._hint = QLabel(tr("theme_editor.hint"))
        hint = self._hint
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        self.content_layout.addWidget(hint)

    def _build_swatch_groups(self) -> None:
        """Build a scrollable list of grouped color swatch rows."""
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.content_layout.addWidget(scroll, 1)

        host = QWidget()
        scroll.setWidget(host)
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        for group, fields in palette_fields_by_group().items():
            layout.addWidget(self._build_group_card(group, fields))
        layout.addStretch(1)

    def _build_group_card(self, group: str, fields: list[PaletteField]) -> QFrame:
        """Build a card holding the swatches for one component group.

        Args:
            group: The group title (e.g. ``"Surfaces"``).
            fields: The editable fields belonging to the group.

        Returns:
            A themed card frame with one labeled swatch row per field.
        """
        card = QFrame()
        card.setObjectName("Card")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(14, 12, 14, 14)
        card_layout.setSpacing(8)

        title = QLabel(group)
        title.setObjectName("GroupLabel")
        card_layout.addWidget(title)

        form = QFormLayout()
        form.setSpacing(8)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        for field in fields:
            swatch = ColorSwatch("#000000", supports_alpha=field.supports_alpha)
            swatch.color_changed.connect(
                lambda value, key=field.key: self._on_color_changed(key, value)
            )
            self._swatches[field.key] = swatch
            form.addRow(QLabel(field.label), swatch)
        card_layout.addLayout(form)
        return card

    # --- Enable/disable -------------------------------------------------------

    def retranslate_ui(self) -> None:
        """Update theme-editor labels/buttons in the active language."""
        self._heading.setText(tr("theme_editor.title"))
        self._lbl_theme.setText(tr("theme_editor.theme"))
        self.save_button.setText(tr("theme_editor.save"))
        self.reset_button.setText(tr("theme_editor.reset_default"))
        self._hint.setText(tr("theme_editor.hint"))

    def _set_actions_enabled(self, enabled: bool) -> None:
        """Enable or disable the editor controls.

        Args:
            enabled: Whether a theme controller is attached.
        """
        self.theme_combo.setEnabled(enabled)
        self.reset_button.setEnabled(enabled)
        for swatch in self._swatches.values():
            swatch.setEnabled(enabled)
        self.save_button.setEnabled(enabled and self._settings is not None)

    def set_services(
        self,
        *,
        theme_controller: ThemeController | None = None,
        settings_manager: SettingsManager | None = None,
    ) -> None:
        """Attach the theme controller and/or settings manager after construction.

        Args:
            theme_controller: Applies live color overrides.
            settings_manager: Persists/loads per-theme overrides.
        """
        if theme_controller is not None:
            self._theme = theme_controller
            self._edited_theme = theme_controller.current_theme
            self._select_combo(self._edited_theme)
        if settings_manager is not None:
            self._settings = settings_manager
        self._set_actions_enabled(self._theme is not None)
        if self.is_loaded:
            self._load_into_swatches()

    # --- Lazy load ------------------------------------------------------------

    def on_first_show(self) -> None:
        """Populate the swatches from the current theme on first display."""
        logger.info("Theme editor: opened (editing '%s').", self._edited_theme)
        self._load_into_swatches()

    def _load_into_swatches(self) -> None:
        """Seed every swatch from the effective palette for the edited theme."""
        if self._theme is not None:
            self._draft = self._theme.overrides_for(self._edited_theme)
            palette = self._theme.effective_palette(self._edited_theme)
        else:
            self._draft = {}
            palette = get_palette(self._edited_theme)
        colors = palette.as_dict()
        for key, swatch in self._swatches.items():
            if key in colors:
                swatch.set_value(colors[key])

    # --- Editing --------------------------------------------------------------

    def _select_combo(self, theme_name: str) -> None:
        """Select the combo entry for a theme without emitting a change."""
        index = self.theme_combo.findData(theme_name)
        if index >= 0:
            self.theme_combo.blockSignals(True)
            self.theme_combo.setCurrentIndex(index)
            self.theme_combo.blockSignals(False)

    def _on_theme_selected(self, _index: int) -> None:
        """Switch the theme being edited (also applies it for live preview)."""
        theme_name = self.theme_combo.currentData()
        if not isinstance(theme_name, str):
            return
        self._edited_theme = theme_name
        # Apply the selected theme so the preview matches what is being edited.
        if self._theme is not None and self._theme.current_theme != get_palette(
            theme_name
        ).name:
            self._theme.apply(theme_name)
        self._load_into_swatches()

    def _on_color_changed(self, key: str, value: str) -> None:
        """Record a color edit and preview it live.

        Args:
            key: The palette field that changed.
            value: The new CSS color string.
        """
        if key not in PALETTE_FIELDS:
            return
        self._draft[key] = value
        if self._theme is not None:
            self._theme.apply_overrides(self._edited_theme, dict(self._draft))

    # --- Persistence ----------------------------------------------------------

    def save(self) -> None:
        """Persist the current draft overrides for the edited theme."""
        if self._settings is None:
            self._emit_error(tr("theme_editor.settings_unavailable"))
            return
        overrides = dict(self._draft)
        theme_name = self._edited_theme
        logger.info("Theme editor: saving %d override(s) for '%s'.", len(overrides), theme_name)
        worker = self._spawn(lambda: self._save_overrides(theme_name, overrides))
        worker.finished_ok.connect(
            lambda _: self.status_message.emit(tr("theme_editor.theme_saved", name=theme_name))
        )
        worker.error.connect(self._emit_error)
        worker.start()

    async def _save_overrides(self, theme_name: str, overrides: dict[str, str]) -> None:
        """Persist a theme's color overrides as a JSON blob.

        Args:
            theme_name: The theme the overrides belong to.
            overrides: Mapping of palette field name to CSS color string.
        """
        assert self._settings is not None
        await self._settings.set(theme_overrides_key(theme_name), overrides)

    def reset_to_default(self) -> None:
        """Clear the edited theme's overrides (live), and persist the clear."""
        logger.info("Theme editor: resetting '%s' to defaults.", self._edited_theme)
        self._draft = {}
        if self._theme is not None:
            self._theme.apply_overrides(self._edited_theme, {})
        self._load_into_swatches()
        if self._settings is not None:
            theme_name = self._edited_theme
            worker = self._spawn(lambda: self._save_overrides(theme_name, {}))
            worker.finished_ok.connect(
                lambda _: self.status_message.emit(
                    tr("theme_editor.theme_reset_default", name=theme_name)
                )
            )
            worker.error.connect(self._emit_error)
            worker.start()
        else:
            self.status_message.emit(
                tr("theme_editor.theme_reset_unsaved", name=self._edited_theme)
            )

    def current_overrides(self) -> dict[str, str]:
        """Return the current draft overrides (for tests/inspection)."""
        return dict(self._draft)

    # --- Worker plumbing ------------------------------------------------------

    def _emit_error(self, message: str) -> None:
        """Surface an error via the status signal."""
        self.status_message.emit(tr("common.error", message=message))

    def _spawn(self, coro_factory: Any) -> Any:
        """Create and track a CallableWorker for an ad-hoc coroutine."""
        from app_newsflow_legacy.workers.base_worker import CallableWorker

        worker = CallableWorker(coro_factory)
        self._track(worker)
        return worker

    def _track(self, worker: Any) -> None:
        """Keep a reference to a worker and drop it when finished."""
        self._workers.append(worker)

        def _cleanup() -> None:
            if worker in self._workers:
                self._workers.remove(worker)

        worker.finished.connect(_cleanup)


__all__ = ["ThemeEditorPage"]
