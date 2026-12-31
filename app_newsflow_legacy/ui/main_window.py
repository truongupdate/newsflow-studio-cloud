"""Application main window.

File: app/ui/main_window.py
Purpose: Compose the desktop shell: a collapsible sidebar, a stacked content
    area with one page per navigation item, a status bar (DB status, last crawl,
    queue count), a dark/light theme toggle, and Ctrl+1..8 navigation shortcuts
    (Requirement 3).
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from PySide6.QtGui import QCloseEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractButton,
    QHBoxLayout,
    QMainWindow,
    QStackedWidget,
    QWidget,
)

from app_newsflow_legacy.core.i18n import tr
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.ui.i18n.controller import I18nController
from app_newsflow_legacy.ui.pages.base_page import BasePage
from app_newsflow_legacy.ui.pages.dashboard import DashboardPage
from app_newsflow_legacy.ui.pages.facebook_manager import FacebookManagerPage
from app_newsflow_legacy.ui.pages.logs import LogsPage
from app_newsflow_legacy.ui.pages.news_feed import NewsFeedPage
from app_newsflow_legacy.ui.pages.reviewphim_tools import ReviewPhimEditorPage
from app_newsflow_legacy.ui.pages.settings import SettingsPage
from app_newsflow_legacy.ui.pages.studio import StudioPage
from app_newsflow_legacy.ui.pages.theme_editor import ThemeEditorPage
from app_newsflow_legacy.ui.pages.tiktok_manager import TikTokManagerPage
from app_newsflow_legacy.ui.pages.video_downloader import VideoDownloaderPage
from app_newsflow_legacy.ui.pages.video_studio import VideoStudioPage
from app_newsflow_legacy.ui.pages.youtube_manager import YouTubeManagerPage
from app_newsflow_legacy.ui.pages.auto_video_publisher import AutoVideoPublisherPage
from app_newsflow_legacy.ui.theme.action_icons import apply_action_icons
from app_newsflow_legacy.ui.theme.controller import ThemeController
from app_newsflow_legacy.ui.widgets.sidebar import Sidebar
from app_newsflow_legacy.ui.widgets.status_bar import StatusBar
from app_newsflow_legacy.ui.windows.navigation import NAV_ITEMS

logger = get_logger("app.ui.main_window")

# Window identity and default geometry.
WINDOW_TITLE = "NewsFlow AI Desktop"
_DEFAULT_WIDTH = 1280
_DEFAULT_HEIGHT = 800
# Maximum number of Ctrl+N navigation shortcuts (Req 3.8).
_MAX_NAV_SHORTCUTS = 8
_SENSITIVE_SETTING_FRAGMENTS = (
    "api_key",
    "secret",
    "token",
    "password",
    "cookie",
    "credential",
)

def _nav_key_for_index(index: int) -> str:
    """Return a stable nav key for ``index`` for logging."""
    for item in NAV_ITEMS:
        if item.index == index:
            return item.key
    return str(index)

def _button_label(button: QAbstractButton) -> str:
    """Return a compact, user-readable button label for logs."""
    text = button.text().replace("&", "").strip()
    if text:
        return " ".join(text.split())
    name = button.objectName().strip()
    if name:
        return name
    return button.__class__.__name__

def _safe_log_value(setting_key: object, value: object) -> object:
    """Return a bounded settings value for logs without leaking secrets."""
    key = str(setting_key).lower()
    if any(fragment in key for fragment in _SENSITIVE_SETTING_FRAGMENTS):
        return "[redacted]"
    if isinstance(value, str):
        compact = " ".join(value.split())
        if len(compact) > 80:
            return f"{compact[:77]}..."
        return compact
    return value


def _make_placeholder(label: str) -> BasePage:
    """Build a simple placeholder page for nav items without a dedicated page.

    Args:
        label: The heading text to show.

    Returns:
        A :class:`BasePage` displaying the label.
    """
    from PySide6.QtWidgets import QLabel

    page = BasePage()
    heading = QLabel(label)
    heading.setObjectName("Muted")
    page.content_layout.addWidget(heading)
    page.content_layout.addStretch(1)
    return page


class MainWindow(QMainWindow):
    """The application's main window and navigation shell.

    Builds one page per :data:`NAV_ITEMS` entry into a :class:`QStackedWidget`,
    keeps the sidebar selection and the stack in sync, persists the theme through
    an injected callback, and wires Ctrl+1..8 to navigation. Pages are created up
    front but load their data lazily on first show (Req 15.7).
    """

    def __init__(
        self,
        *,
        theme_controller: ThemeController,
        i18n_controller: I18nController | None = None,
        tiktok_manager_page: TikTokManagerPage | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """Initialize the main window and its child widgets.

        Args:
            theme_controller: Controls and persists the application theme.
            tiktok_manager_page: Optional pre-built TikTok Manager page.
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self._theme = theme_controller
        self._i18n = i18n_controller or I18nController()
        self.setWindowTitle(WINDOW_TITLE)
        self.resize(_DEFAULT_WIDTH, _DEFAULT_HEIGHT)

        self._sidebar = Sidebar()
        self._stack = QStackedWidget()
        self._status = StatusBar()
        self.setStatusBar(self._status)

        # Build the page for each nav item, in index order.
        self._pages: dict[str, QWidget] = {}
        self._build_pages(
            tiktok_manager_page=tiktok_manager_page or TikTokManagerPage(),
        )

        central = QWidget()
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._sidebar)
        layout.addWidget(self._stack, 1)
        self.setCentralWidget(central)

        # Wire navigation, theme, and language signals.
        self._sidebar.navigation_requested.connect(self.navigate_to)
        self._sidebar.theme_toggle_requested.connect(self._on_theme_toggle)
        self._sidebar.language_toggle_requested.connect(self._on_language_toggle)
        self._i18n.language_changed.connect(self._on_language_changed)
        self._theme.theme_changed.connect(self._on_theme_changed)

        self._install_shortcuts()
        self.navigate_to(0)
        logger.info("MainWindow initialized with %d pages", self._stack.count())

    def _build_pages(
        self,
        *,
        tiktok_manager_page: TikTokManagerPage,
    ) -> None:
        """Create and register one widget per navigation item.

        Args:
            tiktok_manager_page: The TikTok Manager page to mount.
        """
        # Map nav keys to page factories. Every nav item has a dedicated page
        # widget so navigation, lazy loading, and shortcuts work end to end.
        factories: dict[str, Callable[[], QWidget]] = {
            "dashboard": DashboardPage,
            "news_feed": NewsFeedPage,
            "studio": StudioPage,
            "video_studio": VideoStudioPage,
            "tiktok_manager": lambda: tiktok_manager_page,
            "youtube_manager": YouTubeManagerPage,
            "facebook_manager": FacebookManagerPage,
            "reviewphim_tools": ReviewPhimEditorPage,
            "settings": SettingsPage,
            "theme_editor": lambda: ThemeEditorPage(theme_controller=self._theme),
            "logs": LogsPage,
            "auto_video_publisher": AutoVideoPublisherPage,
            "video_downloader": VideoDownloaderPage,
        }
        for item in NAV_ITEMS:
            factory = factories.get(
                item.key, lambda label=item.label: _make_placeholder(label)
            )
            page = factory()
            self._pages[item.key] = page
            self._stack.insertWidget(item.index, page)
            self._connect_page_logging(item.key, page)
            apply_action_icons(page)

    def _connect_page_logging(self, page_key: str, page: QWidget) -> None:
        """Connect page-level UI telemetry to the shared application logger."""
        status_signal = getattr(page, "status_message", None)
        if hasattr(status_signal, "connect"):
            status_signal.connect(
                lambda message, key=page_key: self._log_page_status(key, message)
            )
        error_signal = getattr(page, "error_message", None)
        if hasattr(error_signal, "connect"):
            error_signal.connect(
                lambda message, key=page_key: self._log_page_error(key, message)
            )
        setting_signal = getattr(page, "setting_changed", None)
        if hasattr(setting_signal, "connect"):
            setting_signal.connect(
                lambda setting_key, value, key=page_key: self._log_page_setting(
                    key, setting_key, value
                )
            )
        if isinstance(page, BasePage):
            page.first_shown.connect(
                lambda key=page_key: logger.info("UI tab [%s]: first shown.", key)
            )
        for button in page.findChildren(QAbstractButton):
            if button.property("newsflow_action_logging"):
                continue
            button.setProperty("newsflow_action_logging", True)
            button.clicked.connect(
                lambda _checked=False, key=page_key, widget=button: self._log_button_action(
                    key, widget
                )
            )

    @staticmethod
    def _log_page_status(page_key: str, message: object) -> None:
        """Write a page status/toast message to the log stream."""
        logger.info("UI status [%s]: %s", page_key, message)

    @staticmethod
    def _log_page_error(page_key: str, message: object) -> None:
        """Write a page error/toast message to the log stream."""
        logger.error("UI error [%s]: %s", page_key, message)

    @staticmethod
    def _log_page_setting(page_key: str, setting_key: object, value: object) -> None:
        """Write a sanitized settings change to the log stream."""
        logger.info(
            "UI setting [%s]: %s=%s",
            page_key,
            setting_key,
            _safe_log_value(setting_key, value),
        )

    @staticmethod
    def _log_button_action(page_key: str, button: QAbstractButton) -> None:
        """Write a button press to the log stream before the action runs."""
        label = _button_label(button)
        logger.info("UI action [%s]: clicked '%s'.", page_key, label)

    def _install_shortcuts(self) -> None:
        """Register Ctrl+1..8 shortcuts mapped to navigation indices (Req 3.8)."""
        self._shortcuts: list[QShortcut] = []
        for item in NAV_ITEMS:
            if item.index >= _MAX_NAV_SHORTCUTS:
                continue
            shortcut = QShortcut(QKeySequence(f"Ctrl+{item.index + 1}"), self)
            shortcut.activated.connect(
                lambda index=item.index: self.navigate_to(index)
            )
            self._shortcuts.append(shortcut)

    def navigate_to(self, index: int) -> None:
        """Switch the content area to the page at ``index``.

        Keeps the sidebar selection in sync without re-emitting navigation.

        Args:
            index: The target stack/nav index. Out-of-range values are ignored.
        """
        if not 0 <= index < self._stack.count():
            logger.warning("Navigation ignored: invalid tab index %s.", index)
            return
        self._stack.setCurrentIndex(index)
        self._sidebar.set_current_index(index)
        key = _nav_key_for_index(index)
        logger.info("Navigation: opened tab %s (index=%d).", key, index)

    @property
    def current_index(self) -> int:
        """Return the index of the currently displayed page."""
        return self._stack.currentIndex()

    def page(self, key: str) -> QWidget | None:
        """Return the page widget registered under a nav key.

        Args:
            key: The navigation key (e.g. ``"dashboard"``).

        Returns:
            The page widget, or None if the key is unknown.
        """
        return self._pages.get(key)

    def preload_startup_pages(self) -> None:
        """Eagerly mount tabs that should be ready when the app opens."""
        reviewphim_page = self.page("reviewphim_tools")
        load_editor = getattr(reviewphim_page, "load_editor", None)
        if callable(load_editor):
            logger.info("Startup preload: mounting tab reviewphim_tools.")
            load_editor()

    @property
    def status_bar_widget(self) -> StatusBar:
        """Return the custom status bar (typed accessor for callers/tests)."""
        return self._status

    @property
    def sidebar(self) -> Sidebar:
        """Return the navigation sidebar."""
        return self._sidebar

    @property
    def theme_controller(self) -> ThemeController:
        """Return the theme controller driving the application stylesheet."""
        return self._theme

    def set_db_status(self, connected: bool) -> None:
        """Update the status bar database indicator.

        Args:
            connected: Whether the database is reachable.
        """
        self._status.set_db_status(connected)

    def set_last_crawl(self, when: datetime | None) -> None:
        """Update the status bar last-crawl time.

        Args:
            when: When the last crawl finished, or None.
        """
        self._status.set_last_crawl(when)

    def set_queue_count(self, count: int) -> None:
        """Update the status bar queue counter.

        Args:
            count: Number of queued items.
        """
        self._status.set_queue_count(count)

    @property
    def i18n_controller(self) -> I18nController:
        """Return the language controller driving UI translations."""
        return self._i18n

    def _on_theme_toggle(self) -> None:
        """Toggle the application theme via the controller."""
        new_theme = self._theme.toggle()
        logger.info("Theme toggled to %s", new_theme)

    def _on_theme_changed(self, _theme_name: str) -> None:
        """Refresh palette-derived icons after the stylesheet changes."""
        self._sidebar.refresh_icons()
        apply_action_icons(self._stack)
        reviewphim_page = self.page("reviewphim_tools")
        refresh_theme = getattr(reviewphim_page, "refresh_theme", None)
        if callable(refresh_theme):
            refresh_theme()

    def _on_language_toggle(self) -> None:
        """Toggle the application language via the controller."""
        new_lang = self._i18n.toggle()
        logger.info("Language toggled to %s", new_lang)

    def _on_language_changed(self, lang_code: str) -> None:
        """Re-translate the whole UI after the active language changes.

        Args:
            lang_code: The newly applied language code.
        """
        self._retranslate_all()

    def _retranslate_all(self) -> None:
        """Call retranslate_ui() on the sidebar, status bar, and every page."""
        self.setWindowTitle(tr("app.title"))
        for widget in (self._sidebar, self._status, *self._pages.values()):
            retranslate = getattr(widget, "retranslate_ui", None)
            if callable(retranslate):
                retranslate()
        self._sidebar.refresh_icons()
        apply_action_icons(self._stack)


    def closeEvent(self, event: QCloseEvent) -> None:  # type: ignore[override]
        """Detach per-page log handlers before the window is destroyed."""
        self._detach_page_log_handlers()
        super().closeEvent(event)

    def _detach_page_log_handlers(self) -> None:
        """Remove LogPanel handlers owned by pages from the root logger."""
        for page in self._pages.values():
            log_panel = getattr(page, "_log_panel", None)
            detach = getattr(log_panel, "_detach_handler", None)
            if callable(detach):
                detach()

__all__ = ["WINDOW_TITLE", "MainWindow"]
