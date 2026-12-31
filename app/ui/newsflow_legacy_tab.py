from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QVBoxLayout, QWidget


class NewsFlowLegacyTab(QWidget):
    """Lazy launcher for the preserved NewsFlow AI desktop shell."""

    def __init__(self) -> None:
        super().__init__()
        self._legacy_window: Any | None = None
        self._legacy_context: Any | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)

        title = QLabel("AI News / NewsFlow legacy")
        title.setObjectName("pageTitle")
        layout.addWidget(title)

        self.status_label = QLabel(
            "Project14's original AI News app is preserved in app_newsflow_legacy. "
            "Open it in a separate legacy window when needed."
        )
        self.status_label.setObjectName("pageSubtitle")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        open_button = QPushButton("Open AI News legacy window")
        open_button.clicked.connect(self.open_legacy_window)
        layout.addWidget(open_button)
        layout.addStretch(1)

    def open_legacy_window(self) -> None:
        try:
            from app_newsflow_legacy.bootstrap import build_app_context, wire_pages
            from app_newsflow_legacy.core.constants import DEFAULT_THEME
            from app_newsflow_legacy.ui.main_window import MainWindow as LegacyMainWindow
            from app_newsflow_legacy.ui.theme.controller import ThemeController
            from app_newsflow_legacy.ui.theme.engine import ThemeEngine

            app = QApplication.instance()
            if app is None:
                raise RuntimeError("QApplication is not running")

            if self._legacy_window is None:
                engine = ThemeEngine(app, initial_theme=DEFAULT_THEME)
                controller = ThemeController(engine)
                self._legacy_context = build_app_context()
                self._legacy_window = LegacyMainWindow(theme_controller=controller)
                wire_pages(self._legacy_window, self._legacy_context)
            self._legacy_window.show()
            self._legacy_window.raise_()
            self._legacy_window.activateWindow()
            self.status_label.setText("AI News legacy window is open.")
        except Exception as exc:  # pragma: no cover - UI fallback path
            self.status_label.setText(f"Unable to open AI News legacy window: {exc}")

    def shutdown(self) -> None:
        context = self._legacy_context
        self._legacy_context = None
        if context is not None and hasattr(context, "dispose"):
            context.dispose()

