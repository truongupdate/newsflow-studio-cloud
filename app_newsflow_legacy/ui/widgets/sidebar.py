"""Collapsible navigation sidebar.

File: app/ui/widgets/sidebar.py
Purpose: Provide a collapsible sidebar (expanded ~240px / collapsed ~64px) with a
    branded header, grouped navigation entries (each with a Tabler-style outline
    icon and a clear active highlight), a collapse toggle, and a pill-style
    dark/light theme toggle. Emits signals the MainWindow wires to the content
    stack.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSpacerItem,
    QVBoxLayout,
    QWidget,
)

from app import __version__
from app_newsflow_legacy.core.i18n import LANGUAGE_NAMES, current_language, tr
from app_newsflow_legacy.ui.theme.controller import current_palette
from app_newsflow_legacy.ui.theme.icons import make_icon, make_pixmap
from app_newsflow_legacy.ui.windows.navigation import NAV_ITEMS, NavItem

# Sidebar widths in pixels (Req 3.1).
EXPANDED_WIDTH = 240
COLLAPSED_WIDTH = 64

# Nav key -> bundled icon name (see app.ui.theme.icons).
_NAV_ICONS: dict[str, str] = {
    "dashboard": "dashboard",
    "news_feed": "news",
    "studio": "sparkles",
    "video_studio": "video",
    "tiktok_manager": "tiktok",
    "youtube_manager": "youtube",
    "facebook_manager": "facebook",
    "reviewphim_tools": "sparkles",
    "settings": "settings",
    "theme_editor": "palette",
    "logs": "logs",
    "auto_video_publisher": "video",
    "video_downloader": "video",
}

_NAV_ICON_COLOR_ROLES: dict[str, str] = {
    "dashboard": "info",
    "news_feed": "info",
    "studio": "primary",
    "video_studio": "success",
    "tiktok_manager": "success",
    "youtube_manager": "error",
    "facebook_manager": "info",
    "reviewphim_tools": "primary",
    "settings": "warning",
    "theme_editor": "warning",
    "logs": "text_muted",
    "auto_video_publisher": "success",
    "video_downloader": "primary",
}

# Group headers shown above runs of nav items (by nav key). Values are
# translation keys resolved through tr() so headers follow the active language.
_GROUP_LABEL_KEYS: dict[str, str] = {
    "dashboard": "sidebar.group_overview",
    "news_feed": "sidebar.group_production",
    "settings": "sidebar.group_system",
}


class Sidebar(QFrame):
    """A collapsible vertical navigation bar.

    Renders one checkable button per :class:`NavItem`, keeping exactly one button
    selected at a time. Buttons carry a themed outline icon and show the full
    label when expanded (icon only when collapsed). Emits
    :attr:`navigation_requested` with the target stack index and
    :attr:`theme_toggle_requested` when the theme toggle is hit. A footer shows
    the application version (hidden when collapsed).
    """

    #: Emitted with the destination stack index when a nav button is activated.
    navigation_requested = Signal(int)
    #: Emitted when the collapse/expand toggle changes state (True == collapsed).
    collapsed_changed = Signal(bool)
    #: Emitted when the user requests a theme toggle.
    theme_toggle_requested = Signal()
    #: Emitted when the user requests a language toggle.
    language_toggle_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        """Build the sidebar and its navigation buttons.

        Args:
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self.setObjectName("Sidebar")
        self._collapsed = False
        self._nav_buttons: list[QPushButton] = []
        self._group_labels: list[QLabel] = []
        self._is_dark = True

        self._group = QButtonGroup(self)
        self._group.setExclusive(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 14, 12, 14)
        layout.setSpacing(4)

        self._build_header(layout)
        self._build_nav(layout)

        layout.addItem(
            QSpacerItem(0, 0, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding)
        )

        self._build_footer(layout)

        self._group.idClicked.connect(self.navigation_requested.emit)

        self.setFixedWidth(EXPANDED_WIDTH)
        if self._nav_buttons:
            self._nav_buttons[0].setChecked(True)
        self.refresh_icons()

    # --- Construction helpers ------------------------------------------------

    def _build_header(self, layout: QVBoxLayout) -> None:
        """Build the brand row (logo avatar + app name) and collapse toggle."""
        header = QHBoxLayout()
        header.setContentsMargins(2, 0, 2, 0)
        header.setSpacing(10)

        self._logo = QLabel()
        self._logo.setObjectName("Avatar")
        self._logo.setFixedSize(32, 32)
        self._logo.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._brand = QLabel(tr("sidebar.brand"))
        self._brand.setObjectName("SidebarBrand")

        self._collapse_button = QPushButton()
        self._collapse_button.setObjectName("IconButton")
        self._collapse_button.setToolTip(tr("sidebar.collapse_tooltip"))
        self._collapse_button.setCheckable(False)
        self._collapse_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._collapse_button.setIconSize(QSize(18, 18))
        self._collapse_button.clicked.connect(self.toggle_collapsed)

        header.addWidget(self._logo)
        header.addWidget(self._brand, 1)
        header.addWidget(self._collapse_button)
        layout.addLayout(header)

        divider = QFrame()
        divider.setObjectName("HLine")
        divider.setFrameShape(QFrame.Shape.HLine)
        layout.addSpacing(8)
        layout.addWidget(divider)
        layout.addSpacing(6)
        self._header_divider = divider

    def _build_nav(self, layout: QVBoxLayout) -> None:
        """Build grouped navigation buttons."""
        for item in NAV_ITEMS:
            group_key = _GROUP_LABEL_KEYS.get(item.key)
            if group_key is not None:
                group_label = QLabel(tr(group_key))
                group_label.setObjectName("GroupLabel")
                group_label.setProperty("i18n_key", group_key)
                self._group_labels.append(group_label)
                layout.addWidget(group_label)

            button = self._make_nav_button(item)
            self._nav_buttons.append(button)
            self._group.addButton(button, item.index)
            layout.addWidget(button)

    def _build_footer(self, layout: QVBoxLayout) -> None:
        """Build the language toggle, theme toggle pill, and version footer."""
        self._language_button = QPushButton()
        self._language_button.setObjectName("LanguageToggle")
        self._language_button.setToolTip(tr("sidebar.language_toggle_tooltip"))
        self._language_button.setCheckable(False)
        self._language_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._language_button.setIconSize(QSize(16, 16))
        self._language_button.clicked.connect(self.language_toggle_requested.emit)
        layout.addWidget(self._language_button)
        self._update_language_button()

        self._theme_button = QPushButton()
        self._theme_button.setObjectName("ThemeToggle")
        self._theme_button.setToolTip(tr("sidebar.theme_toggle_tooltip"))
        self._theme_button.setCheckable(False)
        self._theme_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._theme_button.setIconSize(QSize(16, 16))
        self._theme_button.clicked.connect(self.theme_toggle_requested.emit)
        layout.addWidget(self._theme_button)
        self._update_theme_button()

        self._version_label = QLabel(self._version_text())
        self._version_label.setObjectName("Muted")
        self._version_label.setToolTip(f"NewsFlow AI v{__version__}")
        self._version_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addSpacing(6)
        layout.addWidget(self._version_label)

    @staticmethod
    def _version_text(collapsed: bool = False) -> str:
        """Return the version footer text for the given collapsed state.

        Args:
            collapsed: When True, return a compact form suitable for the
                narrow collapsed sidebar.

        Returns:
            The version string to display in the footer label.
        """
        return f"v{__version__}" if collapsed else f"NewsFlow AI  v{__version__}"

    def _make_nav_button(self, item: NavItem) -> QPushButton:
        """Create a checkable navigation button for an item.

        Args:
            item: The navigation item to represent.

        Returns:
            A configured, checkable :class:`QPushButton`.
        """
        i18n_key = f"sidebar.{item.key}"
        label = tr(i18n_key)
        button = QPushButton(f"  {label}")
        button.setObjectName("NavButton")
        button.setCheckable(True)
        button.setToolTip(label)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setProperty("nav_key", item.key)
        button.setProperty("nav_i18n_key", i18n_key)
        button.setProperty("nav_label", label)
        button.setProperty("nav_icon", item.icon)
        button.setProperty("icon_name", _NAV_ICONS.get(item.key, "dashboard"))
        button.setIconSize(QSize(20, 20))
        button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        button.toggled.connect(lambda _checked: self.refresh_icons())
        return button

    # --- Theming -------------------------------------------------------------

    def refresh_icons(self) -> None:
        """Re-render all icons from the active palette.

        Inactive nav items use the muted color; the active item and hovered
        items use the primary accent so the selection reads clearly. Call this
        after a theme change so icons match the new palette.
        """
        palette = current_palette()
        self._is_dark = palette.name != "light"

        # Brand logo: a small accent "bolt" glyph on the avatar tile.
        self._logo.setPixmap(make_pixmap("bolt", palette.primary, px=18))

        self._collapse_button.setIcon(make_icon("menu", palette.text_muted, px=18))

        for button in self._nav_buttons:
            icon_name = str(button.property("icon_name"))
            role = _NAV_ICON_COLOR_ROLES.get(str(button.property("nav_key")), "text_muted")
            color = str(getattr(palette, role, palette.text_muted))
            button.setIcon(make_icon(icon_name, color, px=20))

        self._update_theme_button()

    def _update_theme_button(self) -> None:
        """Refresh the theme toggle's icon and label for the current theme."""
        palette = current_palette()
        # Show the icon of the mode you'd switch *to*, like a real toggle.
        if self._is_dark:
            self._theme_button.setIcon(make_icon("bolt", palette.warning, px=16))
            text = tr("sidebar.dark_mode")
        else:
            self._theme_button.setIcon(make_icon("bolt", palette.primary, px=16))
            text = tr("sidebar.light_mode")
        self._theme_button.setText("" if self._collapsed else f"  {text}")

    def _update_language_button(self) -> None:
        """Refresh the language toggle icon and label for the current language."""
        palette = current_palette()
        lang = current_language()
        lang_name = LANGUAGE_NAMES.get(lang, lang.upper())
        from app_newsflow_legacy.core.logging import get_logger
        get_logger(__name__).info("DEBUG _update_language_button: lang=%r, lang_name=%r, collapsed=%r", lang, lang_name, self._collapsed)
        self._language_button.setIcon(make_icon("bolt", palette.info, px=16))
        self._language_button.setText("" if self._collapsed else f"  {lang_name}")

    # --- State ---------------------------------------------------------------

    @property
    def is_collapsed(self) -> bool:
        """Return whether the sidebar is currently collapsed."""
        return self._collapsed

    def set_collapsed(self, collapsed: bool) -> None:
        """Collapse or expand the sidebar.

        Args:
            collapsed: True to collapse to icons only; False to expand.
        """
        if collapsed == self._collapsed:
            return
        self._collapsed = collapsed
        self.setFixedWidth(COLLAPSED_WIDTH if collapsed else EXPANDED_WIDTH)

        for button in self._nav_buttons:
            label = str(button.property("nav_label"))
            button.setText("" if collapsed else f"  {label}")

        # Group labels and the brand text only make sense when expanded.
        for group_label in self._group_labels:
            group_label.setVisible(not collapsed)
        self._brand.setVisible(not collapsed)

        self._update_language_button()
        self._update_theme_button()
        self._version_label.setText(self._version_text(collapsed))
        self.collapsed_changed.emit(collapsed)

    def toggle_collapsed(self) -> bool:
        """Toggle the collapsed state.

        Returns:
            The new collapsed state (True == collapsed).
        """
        self.set_collapsed(not self._collapsed)
        return self._collapsed

    def set_current_index(self, index: int) -> None:
        """Mark the button for ``index`` as selected without emitting signals.

        Args:
            index: The stack/nav index to select. Out-of-range values are ignored.
        """
        button = self._group.button(index)
        if button is not None:
            button.setChecked(True)
            self.refresh_icons()

    def retranslate_ui(self) -> None:
        """Update all translatable text after a language change.

        Called when the I18nController emits language_changed.
        """
        from app_newsflow_legacy.core.logging import get_logger
        get_logger(__name__).info("DEBUG retranslate_ui called, current_language=%r", current_language())
        self._brand.setText(tr("sidebar.brand"))
        self._collapse_button.setToolTip(tr("sidebar.collapse_tooltip"))

        for button in self._nav_buttons:
            key = str(button.property("nav_i18n_key"))
            label = tr(key)
            button.setText("" if self._collapsed else f"  {label}")
            button.setToolTip(label)
            button.setProperty("nav_label", label)

        for group_label in self._group_labels:
            key = str(group_label.property("i18n_key"))
            group_label.setText(tr(key))

        self._language_button.setToolTip(tr("sidebar.language_toggle_tooltip"))
        self._theme_button.setToolTip(tr("sidebar.theme_toggle_tooltip"))
        self._update_language_button()
        self._update_theme_button()
