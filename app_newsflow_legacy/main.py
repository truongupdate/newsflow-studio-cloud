"""Application entry point.

File: app/main.py
Purpose: Bootstrap the Qt application, configure logging, apply the theme, and
    show the :class:`~app.ui.main_window.MainWindow`. This is the target of the
    ``newsflow`` console script declared in ``pyproject.toml`` and can also be
    run directly with ``python -m app.main``.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

# CRITICAL: Force UTF-8 encoding BEFORE importing app modules
import app_newsflow_legacy.encoding_setup  # noqa: F401

import sys
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import (
    QEasingCurve,
    QPropertyAnimation,
    Qt,
    QThread,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app_newsflow_legacy.bootstrap import AppContext, build_app_context, wire_pages
from app_newsflow_legacy.core.constants import DEFAULT_THEME
from app_newsflow_legacy.core.i18n import tr
from app_newsflow_legacy.core.logging import configure_logging, get_logger
from app_newsflow_legacy.ui.main_window import MainWindow
from app_newsflow_legacy.ui.theme.controller import ThemeController
from app_newsflow_legacy.ui.theme.engine import ThemeEngine
from app_newsflow_legacy.ui.widgets.spinner import Spinner

logger = get_logger(__name__)

# Default directory for the rotating log file. Prefer a project-local
# ``<project>/logs`` folder so the user can find logs next to the app they
# launched; fall back to the home directory only when the project folder is
# read-only (e.g. installed as a frozen bundle under Program Files).
def _resolve_default_log_dir() -> Path:
    project_logs = Path(__file__).resolve().parents[1] / "logs"
    try:
        project_logs.mkdir(parents=True, exist_ok=True)
        # Probe write access — read-only installs raise PermissionError here.
        probe = project_logs / ".write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return project_logs
    except (OSError, PermissionError):
        return Path.home() / ".newsflow_ai" / "logs"


_DEFAULT_LOG_DIR = _resolve_default_log_dir()

ContextBuilder = Callable[[], AppContext]
PageWirer = Callable[[MainWindow, AppContext], None]

class StartupLoadingOverlay(QWidget):
    """Standalone splash window shown while the runtime context is built.

    Rendered as a frameless, full-screen translucent backdrop with a centered
    elevated card so it is the only thing visible during startup; the main
    window stays hidden until every service (and the editor tools) finished
    loading. The card and backdrop fade in for a smoother first impression.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(None)
        self.setObjectName("StartupOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._main_window = parent

        self._card = QFrame(self)
        self._card.setObjectName("StartupCard")
        self._card.setMinimumWidth(360)
        self._card.setMaximumWidth(440)
        self._card.setSizePolicy(
            QSizePolicy.Policy.Maximum,
            QSizePolicy.Policy.Fixed,
        )
        # Soft elevation so the card floats above the dimmed backdrop.
        shadow = QGraphicsDropShadowEffect(self._card)
        shadow.setBlurRadius(48)
        shadow.setOffset(0, 16)
        shadow.setColor(QColor(0, 0, 0, 160))
        self._card.setGraphicsEffect(shadow)

        self._glyph = QLabel("\u25b6", self._card)
        self._glyph.setObjectName("StartupGlyph")
        self._glyph.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._spinner = Spinner(self._card, diameter=30, line_width=4)
        self._title = QLabel(tr("startup.loading_title"), self._card)
        self._title.setObjectName("StartupBrand")
        self._status = QLabel(tr("startup.loading_status"), self._card)
        self._status.setObjectName("StartupStatus")
        self._status.setWordWrap(True)
        self._progress = QProgressBar(self._card)
        self._progress.setObjectName("StartupProgress")
        self._progress.setRange(0, 0)
        self._progress.setTextVisible(False)

        heading = QHBoxLayout()
        heading.setSpacing(12)
        heading.addWidget(self._glyph)
        heading.addWidget(self._title, 1)
        heading.addWidget(self._spinner)

        card_layout = QVBoxLayout(self._card)
        card_layout.setContentsMargins(28, 26, 28, 26)
        card_layout.setSpacing(14)
        card_layout.addLayout(heading)
        card_layout.addWidget(self._status)
        card_layout.addWidget(self._progress)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 24, 24, 24)
        outer.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self._card)
        row.addStretch(1)
        outer.addLayout(row)
        outer.addStretch(1)

        # Fade-in animation for the whole overlay (backdrop + card).
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setDuration(260)
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self._fade.setEasingCurve(QEasingCurve.Type.OutCubic)

        self.resize(560, 320)
        self.hide()

    def _cover_screen(self) -> None:
        """Resize the overlay to fully cover the target screen."""
        screen = None
        if self._main_window is not None and self._main_window.screen() is not None:
            screen = self._main_window.screen()
        app = QApplication.instance()
        if screen is None and isinstance(app, QApplication):
            screen = app.primaryScreen()
        if screen is not None:
            self.setGeometry(screen.geometry())

    def retranslate_ui(self) -> None:
        """Refresh visible copy when language changes during startup."""
        self._title.setText(tr("startup.loading_title"))
        self._status.setText(tr("startup.loading_status"))

    def show_loading(self) -> None:
        """Show the loading card and start its spinner with a soft fade-in."""
        self._progress.show()
        self.retranslate_ui()
        self._cover_screen()
        self.setWindowOpacity(0.0)
        self.show()
        self.raise_()
        self.activateWindow()
        self._spinner.start()
        self._fade.stop()
        self._fade.start()

    def show_error(self, message: str) -> None:
        """Show a startup error briefly without blocking the main window."""
        self._status.setText(tr("startup.failed", message=message))
        self._progress.hide()
        self._spinner.stop()
        self._cover_screen()
        self.setWindowOpacity(1.0)
        self.show()
        self.raise_()

    def hide_loading(self) -> None:
        """Fade the overlay out, then hide it and stop its animation."""
        fade_out = QPropertyAnimation(self, b"windowOpacity", self)
        fade_out.setDuration(220)
        fade_out.setStartValue(self.windowOpacity())
        fade_out.setEndValue(0.0)
        fade_out.setEasingCurve(QEasingCurve.Type.InCubic)

        def _finish() -> None:
            self._spinner.stop()
            self.hide()
            self.setWindowOpacity(1.0)

        fade_out.finished.connect(_finish)
        self._fade_out = fade_out  # keep a ref so it isn't GC'd mid-animation
        fade_out.start()

class _ContextBuildWorker(QThread):
    """Run the synchronous application context builder off the UI thread."""

    finished_ok = Signal(object)
    error = Signal(str)

    def __init__(self, builder: ContextBuilder) -> None:
        super().__init__()
        self._builder = builder

    def run(self) -> None:  # pragma: no cover - exercised through controller tests
        try:
            self.finished_ok.emit(self._builder())
        except Exception as exc:
            logger.exception("Application context startup failed: %s", exc)
            self.error.emit(str(exc))

class StartupController:
    """Own background startup, page wiring, loading UI, and context disposal."""

    def __init__(
        self,
        window: MainWindow,
        *,
        context_builder: ContextBuilder = build_app_context,
        page_wirer: PageWirer = wire_pages,
    ) -> None:
        self.window = window
        self.context: AppContext | None = None
        self.loading_overlay = StartupLoadingOverlay(window)
        self._context_builder = context_builder
        self._page_wirer = page_wirer
        self._worker: _ContextBuildWorker | None = None

    def start(self) -> None:
        """Show loading UI and begin context construction on a worker thread."""
        if self._worker is not None and self._worker.isRunning():
            return
        self.loading_overlay.show_loading()
        worker = _ContextBuildWorker(self._context_builder)
        worker.finished_ok.connect(self._on_context_ready)
        worker.error.connect(self._on_context_error)
        worker.finished.connect(worker.deleteLater)
        self._worker = worker
        worker.start()

    def _on_context_ready(self, context: object) -> None:
        if not isinstance(context, AppContext):
            self._on_context_error("Context builder returned an invalid result.")
            return
        self.context = context
        self.window._app_context = context  # type: ignore[attr-defined]
        try:
            self._page_wirer(self.window, context)
        except Exception as exc:  # pragma: no cover - defensive startup guard
            logger.exception("Failed to wire UI pages after startup: %s", exc)
            self.window.set_db_status(False)
            self.loading_overlay.show_error(str(exc))
            QTimer.singleShot(2500, self._reveal_main_window)
            return
        self._reveal_main_window()

    def _reveal_main_window(self) -> None:
        """Hide the splash and show the fully-loaded main window."""
        if not self.window.isVisible():
            self._preload_startup_pages()
        self.loading_overlay.hide_loading()
        if not self.window.isVisible():
            self.window.show()
        self.window.raise_()
        self.window.activateWindow()

    def _preload_startup_pages(self) -> None:
        """Mount startup-critical pages before the shell becomes interactive."""
        preload = getattr(self.window, "preload_startup_pages", None)
        if not callable(preload):
            return
        try:
            preload()
        except Exception as exc:  # pragma: no cover - defensive startup guard
            logger.exception("Failed to preload startup pages: %s", exc)

    def _on_context_error(self, message: str) -> None:
        self.window.set_db_status(False)
        self.loading_overlay.show_error(message)
        QTimer.singleShot(2500, self._reveal_main_window)

    def dispose(self) -> None:
        """Release the startup worker and application context on shutdown."""
        worker = self._worker
        if worker is not None:
            try:
                if worker.isRunning():
                    worker.wait()
            except RuntimeError:
                # Qt may already have deleted the C++ worker object during app
                # shutdown; disposing the remaining Python context is still OK.
                pass
            finally:
                self._worker = None
        if self.context is not None:
            self.context.dispose()
            self.context = None


def build_main_window(
    app: QApplication, context: AppContext | None = None
) -> MainWindow:
    """Construct the themed main window for a given QApplication.

    Args:
        app: The running QApplication instance to theme.
        context: Optional pre-built runtime context. When provided, its services
            are wired into the relevant pages and the status bar reflects the
            database connection state.

    Returns:
        A ready-to-show :class:`MainWindow`.
    """
    engine = ThemeEngine(app, initial_theme=DEFAULT_THEME)
    controller = ThemeController(engine)
    window = MainWindow(theme_controller=controller)
    if context is not None:
        wire_pages(window, context)
    return window


def main(argv: list[str] | None = None) -> int:
    """Run the NewsFlow AI desktop application.

    Args:
        argv: Optional command-line arguments (defaults to ``sys.argv``).

    Returns:
        The Qt application exit code.
    """
    configure_logging(_DEFAULT_LOG_DIR)
    logger.info("Starting NewsFlow AI Desktop")

    app = QApplication.instance() or QApplication(argv if argv is not None else sys.argv)
    if not isinstance(app, QApplication):  # pragma: no cover - defensive
        app = QApplication(argv if argv is not None else sys.argv)

    # Set font that supports Vietnamese characters
    font = QFont()
    font.setFamily("Segoe UI")  # Windows default font with Vietnamese support
    font.setPointSize(9)
    app.setFont(font)

    window = build_main_window(app)
    startup = StartupController(window)
    window._startup_controller = startup  # type: ignore[attr-defined]
    # Do not show the main window yet: the splash is the only thing visible
    # until the runtime context is ready and startup-critical tabs are preloaded.
    startup.start()
    try:
        return app.exec()
    finally:
        startup.dispose()


if __name__ == "__main__":  # pragma: no cover - process entry point
    raise SystemExit(main())
