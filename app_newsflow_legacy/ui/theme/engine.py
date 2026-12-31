"""Theme engine.

File: app/ui/theme/engine.py
Purpose: Generate a Qt stylesheet (QSS) from a palette and apply it to a
    QApplication, tracking the active theme and supporting toggling.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from string import Template

from PySide6.QtWidgets import QApplication

from app_newsflow_legacy.core.constants import DEFAULT_THEME, THEME_DARK, THEME_LIGHT
from app_newsflow_legacy.ui.theme.palette import Palette, get_palette

# QSS template using $-substitution from a palette dict. Keeps colors data-driven.
_QSS_TEMPLATE = Template(
    """
    QWidget {
        background-color: $bg;
        color: $text;
        font-family: "Segoe UI", "Arial", "Tahoma";
        font-size: 13px;
    }

    QMainWindow, QStackedWidget, QScrollArea, QScrollArea > QWidget > QWidget {
        background-color: $bg;
    }

    /* --- Surfaces ---------------------------------------------------- */
    QFrame#Surface, QWidget#Surface {
        background-color: $surface;
        border: 1px solid $border;
        border-radius: 12px;
    }
    QFrame#Card {
        background-color: $surface;
        border: 1px solid $border;
        border-radius: 12px;
    }

    /* --- Startup splash ---------------------------------------------- */
    QWidget#StartupOverlay {
        background-color: rgba(8, 11, 15, 0.55);
    }
    QFrame#StartupCard {
        background-color: $surface;
        border: 1px solid $border;
        border-radius: 18px;
    }
    QLabel#StartupBrand {
        color: $text;
        font-size: 20px;
        font-weight: 800;
        letter-spacing: 0.3px;
    }
    QLabel#StartupGlyph {
        color: $primary;
        font-size: 30px;
        font-weight: 800;
    }
    QLabel#StartupStatus { color: $text_muted; font-size: 13px; }
    QProgressBar#StartupProgress {
        background-color: $surface_alt;
        border: none;
        border-radius: 5px;
        height: 6px;
    }
    QProgressBar#StartupProgress::chunk {
        background-color: $primary;
        border-radius: 5px;
    }
    QFrame#HLine { background-color: $border; border: none; max-height: 1px; }

    /* --- Typography -------------------------------------------------- */
    QLabel#Muted { color: $text_muted; }
    QLabel#PageTitle { font-size: 18px; font-weight: 700; }
    QLabel#PanelTitle { font-size: 14px; font-weight: 700; }
    QLabel#Breadcrumb { color: $text_muted; font-size: 12px; }
    QLabel#SidebarBrand { font-size: 15px; font-weight: 700; }
    QLabel#GroupLabel {
        color: $text_muted;
        font-size: 10px;
        font-weight: 700;
        padding: 4px 10px 2px 10px;
    }
    QLabel#CardTitle {
        color: $text;
        font-size: 14px;
        font-weight: 700;
        padding: 2px 0px 6px 0px;
    }
    QLabel#FieldLabel { color: $text_muted; font-size: 13px; }
    QLabel#Success { color: $success; font-weight: 600; }
    QLabel#Error { color: $error; font-weight: 600; }

    /* --- Buttons ----------------------------------------------------- */
    QPushButton {
        background-color: $surface_alt;
        color: $text;
        border: 1px solid $border;
        border-radius: 10px;
        padding: 8px 14px;
        min-height: 24px;
    }
    QPushButton:hover { background-color: $surface; border-color: $primary_soft; }
    QPushButton:pressed { background-color: $primary_soft; padding-top: 9px; padding-bottom: 7px; }
    QPushButton:disabled { color: $text_muted; background-color: $surface; border-color: $border; }
    QPushButton#Primary {
        background-color: $primary;
        color: #ffffff;
        border: none;
        font-weight: 600;
    }
    QPushButton#Primary:hover { background-color: $primary_hover; }
    QPushButton#Primary:disabled {
        background-color: $surface_alt;
        color: $text_muted;
    }
    QPushButton#Ghost {
        background-color: transparent;
        border: 1px solid $border;
    }
    QPushButton#Ghost:hover { background-color: $surface_alt; }
    QPushButton#Danger, QPushButton#Destructive {
        background-color: $error;
        color: #ffffff;
        border: none;
        font-weight: 600;
    }

    /* --- Sidebar ----------------------------------------------------- */
    QFrame#Sidebar {
        background-color: $surface;
        border: none;
        border-right: 1px solid $border;
        border-radius: 0px;
        border-top-right-radius: 14px;
        border-bottom-right-radius: 14px;
    }
    QPushButton#NavButton {
        background-color: transparent;
        color: $text_muted;
        border: none;
        border-radius: 10px;
        padding: 9px 12px;
        text-align: left;
        font-size: 13px;
    }
    QPushButton#NavButton:hover {
        background-color: $surface_alt;
        color: $text;
    }
    QPushButton#NavButton:checked {
        background-color: $primary_soft;
        color: $text;
        font-weight: 600;
    }
    QPushButton#IconButton {
        background-color: transparent;
        border: none;
        border-radius: 10px;
        padding: 8px;
    }
    QPushButton#IconButton:hover { background-color: $surface_alt; }

    /* --- Theme toggle pill ------------------------------------------- */
    QPushButton#ThemeToggle {
        background-color: $surface_alt;
        color: $text;
        border: 1px solid $border;
        border-radius: 16px;
        padding: 6px 12px;
        text-align: left;
    }
    QPushButton#ThemeToggle:hover { background-color: $primary_soft; border-color: $primary_soft; }

    /* --- Inputs ------------------------------------------------------ */
    QLineEdit, QTextEdit, QPlainTextEdit, QTextBrowser,
    QComboBox, QSpinBox, QDoubleSpinBox, QDateEdit, QTimeEdit {
        background-color: $surface;
        color: $text;
        border: 1px solid $border;
        border-radius: 10px;
        padding: 8px 12px;
        min-height: 22px;
        selection-background-color: $primary;
        selection-color: #ffffff;
    }
    QLineEdit:hover, QTextEdit:hover, QPlainTextEdit:hover, QTextBrowser:hover,
    QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover, QDateEdit:hover, QTimeEdit:hover {
        border: 1px solid $primary_soft;
    }
    QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QTextBrowser:focus,
    QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QDateEdit:focus, QTimeEdit:focus {
        border: 1px solid $primary;
    }
    QLineEdit:disabled, QTextEdit:disabled, QPlainTextEdit:disabled, QTextBrowser:disabled,
    QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled,
    QDateEdit:disabled, QTimeEdit:disabled {
        color: $text_muted;
        background-color: $surface;
    }
    QComboBox::drop-down {
        border: none;
        width: 26px;
        subcontrol-origin: padding;
        subcontrol-position: center right;
    }
    QComboBox::down-arrow {
        image: none;
        width: 0px;
        height: 0px;
        border-left: 4px solid transparent;
        border-right: 4px solid transparent;
        border-top: 5px solid $text_muted;
        margin-right: 10px;
    }
    QComboBox QAbstractItemView {
        background-color: $surface_alt;
        border: 1px solid $border;
        border-radius: 10px;
        padding: 4px;
        selection-background-color: $primary_soft;
        selection-color: $text;
        outline: none;
    }
    QComboBox QAbstractItemView::item {
        min-height: 26px;
        padding: 2px 8px;
        border-radius: 7px;
    }

    QCheckBox {
        spacing: 8px;
    }
    QCheckBox::indicator {
        width: 16px;
        height: 16px;
        border: 1px solid $border;
        border-radius: 5px;
        background-color: $surface;
    }
    QCheckBox::indicator:hover { border-color: $primary; }
    QCheckBox::indicator:checked {
        background-color: $primary;
        border-color: $primary;
        image: url($check_icon);
    }

    /* Item-view (table/list) checkboxes. Without this they fall back to the
       native indicator, which is nearly invisible on the light theme. */
    QAbstractItemView::indicator,
    QTableView::indicator,
    QListView::indicator,
    QTreeView::indicator {
        width: 16px;
        height: 16px;
        border: 1px solid $text_muted;
        border-radius: 5px;
        background-color: $surface;
    }
    QAbstractItemView::indicator:hover,
    QTableView::indicator:hover,
    QListView::indicator:hover,
    QTreeView::indicator:hover {
        border-color: $primary;
    }
    QAbstractItemView::indicator:checked,
    QTableView::indicator:checked,
    QListView::indicator:checked,
    QTreeView::indicator:checked {
        background-color: $primary;
        border-color: $primary;
        image: url($check_icon);
    }
    QAbstractItemView::indicator:indeterminate,
    QTableView::indicator:indeterminate,
    QListView::indicator:indeterminate,
    QTreeView::indicator:indeterminate {
        background-color: $primary_soft;
        border-color: $primary;
    }

    QTabWidget::pane {
        border: 1px solid $border;
        border-radius: 12px;
        background-color: $surface;
        top: -1px;
    }
    QTabBar::tab {
        background-color: transparent;
        color: $text_muted;
        border: 1px solid transparent;
        border-bottom: none;
        border-top-left-radius: 10px;
        border-top-right-radius: 10px;
        padding: 9px 15px;
        margin-right: 4px;
        min-height: 20px;
    }
    QTabBar::tab:hover {
        background-color: $surface_alt;
        color: $text;
    }
    QTabBar::tab:selected {
        background-color: $surface;
        color: $text;
        border-color: $border;
        font-weight: 600;
    }

    /* --- Tables ------------------------------------------------------ */
    QTableWidget, QTableView {
        background-color: $surface;
        alternate-background-color: $bg;
        border: 1px solid $border;
        border-radius: 12px;
        gridline-color: transparent;
        selection-background-color: $primary_soft;
        selection-color: $text;
        outline: none;
    }
    QTableWidget::item, QTableView::item {
        padding: 8px 10px;
        border-bottom: 1px solid $border;
    }
    QTableWidget::item:hover, QTableView::item:hover {
        background-color: $surface_alt;
    }
    QTableWidget::item:selected, QTableView::item:selected {
        background-color: $primary_soft;
        color: $text;
    }
    QHeaderView::section {
        background-color: $surface_alt;
        color: $text_muted;
        padding: 8px 10px;
        border: none;
        border-bottom: 1px solid $border;
        font-weight: 600;
    }
    QHeaderView::section:first { border-top-left-radius: 12px; }
    QHeaderView::section:last { border-top-right-radius: 12px; }
    QTableCornerButton::section {
        background-color: $surface_alt;
        border: none;
    }

    /* --- Status badges (cell widgets) -------------------------------- */
    QLabel#Badge_pending {
        background-color: rgba(245, 158, 11, 0.16);
        color: $warning; border-radius: 11px; padding: 2px 10px; font-weight: 600;
    }
    QLabel#Badge_rendering {
        background-color: rgba(56, 189, 248, 0.16);
        color: $info; border-radius: 11px; padding: 2px 10px; font-weight: 600;
    }
    QLabel#Badge_done {
        background-color: rgba(34, 197, 94, 0.16);
        color: $success; border-radius: 11px; padding: 2px 10px; font-weight: 600;
    }
    QLabel#Badge_failed {
        background-color: rgba(239, 68, 68, 0.16);
        color: $error; border-radius: 11px; padding: 2px 10px; font-weight: 600;
    }
    QLabel#Badge_neutral {
        background-color: $surface_alt;
        color: $text_muted; border-radius: 11px; padding: 2px 10px; font-weight: 600;
    }

    /* --- Account/status pills (existing widgets) --------------------- */
    QLabel#Badge_connected { background-color: $success; color: #ffffff;
        border-radius: 12px; padding: 2px 10px; font-size: 11px; }
    QLabel#Badge_disabled { background-color: $text_muted; color: #ffffff;
        border-radius: 12px; padding: 2px 10px; font-size: 11px; }
    QLabel#Avatar { background-color: $surface_alt; color: $text;
        border: 1px solid $border; border-radius: 10px; font-weight: bold; }

    /* --- Scrollbars -------------------------------------------------- */
    QScrollBar:vertical {
        background: transparent; width: 12px; margin: 2px;
    }
    QScrollBar::handle:vertical {
        background: $border; border-radius: 6px; min-height: 28px;
    }
    QScrollBar::handle:vertical:hover { background: $text_muted; }
    QScrollBar:horizontal {
        background: transparent; height: 12px; margin: 2px;
    }
    QScrollBar::handle:horizontal {
        background: $border; border-radius: 6px; min-width: 28px;
    }
    QScrollBar::handle:horizontal:hover { background: $text_muted; }
    QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; }
    QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }

    QMenu {
        background-color: $surface;
        color: $text;
        border: 1px solid $border;
        border-radius: 12px;
        padding: 6px;
    }
    QMenu::item {
        padding: 7px 24px 7px 10px;
        border-radius: 8px;
    }
    QMenu::item:selected {
        background-color: $primary_soft;
        color: $text;
    }

    /* --- Progress bar ------------------------------------------------ */
    QProgressBar {
        background-color: $surface_alt;
        border: none; border-radius: 8px; height: 8px; text-align: center;
        color: $text_muted;
    }
    QProgressBar::chunk { background-color: $primary; border-radius: 8px; }

    /* --- Toasts ------------------------------------------------------ */
    QLabel#Toast_success { background-color: $success; color: #ffffff;
        border-radius: 12px; padding: 10px 14px; font-weight: 600; }
    QLabel#Toast_error { background-color: $error; color: #ffffff;
        border-radius: 12px; padding: 10px 14px; font-weight: 600; }
    QLabel#Toast_warning { background-color: $warning; color: #ffffff;
        border-radius: 12px; padding: 10px 14px; font-weight: 600; }
    QLabel#Toast_info { background-color: $info; color: #ffffff;
        border-radius: 12px; padding: 10px 14px; font-weight: 600; }

    /* --- Status bar -------------------------------------------------- */
    QStatusBar {
        background-color: $surface;
        color: $text_muted;
        border-top: 1px solid $border;
        border-top-left-radius: 12px;
        border-top-right-radius: 12px;
    }
    QStatusBar::item { border: none; }

    QToolTip {
        background-color: $surface_alt;
        color: $text;
        border: 1px solid $border;
        border-radius: 8px;
        padding: 4px 8px;
    }
    """
)


def _check_icon_path(color: str = "#ffffff") -> str:
    """Return a filesystem path to a cached check-mark SVG for QSS ``image:``.

    The SVG is written once to a temp cache file and reused. The path is
    returned with forward slashes so it is valid inside a Qt ``url(...)``.
    """
    import tempfile
    from pathlib import Path

    safe = "".join(ch for ch in color if ch.isalnum())
    cache_path = Path(tempfile.gettempdir()) / f"newsflow_check_{safe}.svg"
    if not cache_path.is_file():
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" '
            'viewBox="0 0 24 24" fill="none" stroke="' + color + '" '
            'stroke-width="3" stroke-linecap="round" stroke-linejoin="round">'
            '<path d="M5 12l5 5l10 -10"/></svg>'
        )
        try:
            cache_path.write_text(svg, encoding="utf-8")
        except OSError:
            return ""
    return cache_path.as_posix()


def build_qss(palette: Palette) -> str:
    """Generate a QSS string from a palette.

    Args:
        palette: The palette to render.

    Returns:
        A QSS stylesheet string with all colors substituted.
    """
    values = palette.as_dict()
    values["check_icon"] = _check_icon_path()
    return _QSS_TEMPLATE.substitute(values)


class ThemeEngine:
    """Applies and toggles themes on a QApplication.

    Supports per-theme color overrides: a mapping of palette field name to a CSS
    color string can be registered per theme name. When a theme is applied, its
    base palette is merged with any registered overrides before the QSS is built,
    so the Theme Editor can recolor individual UI components at runtime.
    """

    def __init__(self, app: QApplication, initial_theme: str = DEFAULT_THEME) -> None:
        """Initialize and apply the initial theme.

        Args:
            app: The QApplication to style.
            initial_theme: Theme name to apply first.
        """
        self._app = app
        self._current = initial_theme
        self._overrides: dict[str, dict[str, str]] = {}
        self.apply(initial_theme)

    @property
    def current_theme(self) -> str:
        """Return the name of the currently applied theme."""
        return self._current

    def effective_palette(self, theme_name: str | None = None) -> Palette:
        """Return the palette for a theme with its overrides merged in.

        Args:
            theme_name: Theme identifier; defaults to the current theme.

        Returns:
            The base palette merged with any registered overrides.
        """
        name = theme_name or self._current
        base = get_palette(name)
        overrides = self._overrides.get(base.name)
        return base.with_overrides(overrides) if overrides else base

    def set_overrides(self, theme_name: str, overrides: dict[str, str]) -> None:
        """Register (replacing) the color overrides for a theme.

        Does not re-apply the stylesheet; call :meth:`apply` (or
        :meth:`reapply`) afterwards to make the change visible.

        Args:
            theme_name: The theme the overrides belong to.
            overrides: Mapping of palette field name to a CSS color string. An
                empty mapping clears the theme's overrides.
        """
        base = get_palette(theme_name)
        if overrides:
            self._overrides[base.name] = dict(overrides)
        else:
            self._overrides.pop(base.name, None)

    def overrides_for(self, theme_name: str | None = None) -> dict[str, str]:
        """Return a copy of the registered overrides for a theme.

        Args:
            theme_name: Theme identifier; defaults to the current theme.

        Returns:
            A copy of the theme's override mapping (empty when none).
        """
        name = get_palette(theme_name or self._current).name
        return dict(self._overrides.get(name, {}))

    def apply(self, theme_name: str) -> str:
        """Apply a theme by name to the application.

        Args:
            theme_name: Theme identifier (``"dark"`` or ``"light"``).

        Returns:
            The name of the theme actually applied.
        """
        palette = self.effective_palette(theme_name)
        self._app.setStyleSheet(build_qss(palette))
        self._current = palette.name
        return self._current

    def reapply(self) -> str:
        """Re-apply the current theme (e.g. after overrides change).

        Returns:
            The name of the current theme.
        """
        return self.apply(self._current)

    def toggle(self) -> str:
        """Switch between dark and light themes.

        Returns:
            The name of the newly applied theme.
        """
        next_theme = THEME_LIGHT if self._current == THEME_DARK else THEME_DARK
        return self.apply(next_theme)
