"""Collapsible in-page log panel widget.

File: app/ui/widgets/log_panel.py
Purpose: A reusable widget that captures recent application log records into
    a ring buffer and displays them in a read-only text area. Each page can
    embed one of these and toggle its visibility via a "Show Logs" button.
Author: NewsFlow AI Team
Date: 2026-06-02
"""

from __future__ import annotations

import logging
from collections import deque

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

# Maximum number of log lines kept in the ring buffer.
_MAX_LINES = 500

# Format for log lines shown in the panel.
_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"


class _SignalBridge(QObject):
    """Qt signal bridge so the logging handler can emit cross-thread."""

    new_record = Signal(str)


class _InMemoryHandler(logging.Handler):
    """A logging handler that keeps the last N formatted lines in memory.

    Emits a Qt signal whenever a new record arrives so the UI can update
    in real time on the main thread.
    """

    def __init__(
        self,
        max_lines: int = _MAX_LINES,
        *,
        logger_prefixes: tuple[str, ...] = (),
    ) -> None:
        super().__init__()
        self._buffer: deque[str] = deque(maxlen=max_lines)
        self._logger_prefixes = tuple(prefix for prefix in logger_prefixes if prefix)
        self._bridge = _SignalBridge()
        self.setFormatter(logging.Formatter(_FORMAT))

    @property
    def new_record(self) -> Signal:
        """Signal emitted with a formatted log line on each new record."""
        return self._bridge.new_record

    def emit(self, record: logging.LogRecord) -> None:
        """Format and buffer the record, then emit the signal."""
        if self._logger_prefixes and not record.name.startswith(self._logger_prefixes):
            return
        try:
            line = self.format(record)
            self._buffer.append(line)
            self._bridge.new_record.emit(line)
        except Exception:
            self.handleError(record)

    @property
    def lines(self) -> list[str]:
        """Return all buffered lines (oldest first)."""
        return list(self._buffer)

    def set_max_lines(self, max_lines: int) -> None:
        """Resize the buffer while preserving the newest existing lines."""
        bounded = max(1, int(max_lines))
        self._buffer = deque(self._buffer, maxlen=bounded)


class LogPanel(QWidget):
    """A collapsible panel displaying recent application log output.

    Usage:
        panel = LogPanel(parent=self)
        layout.addWidget(panel)

    The panel starts hidden. Call :meth:`toggle` or connect its toggle button.
    It attaches to the root logger on construction and detaches on destruction.
    """

    def __init__(
        self,
        *,
        parent: QWidget | None = None,
        title: str = "Logs",
        max_lines: int = _MAX_LINES,
        logger_prefixes: tuple[str, ...] = (),
    ) -> None:
        super().__init__(parent)
        self._title = str(title or "Logs")
        self._handler = _InMemoryHandler(max_lines, logger_prefixes=logger_prefixes)
        self._visible = False
        self._build_ui()
        self._attach_handler()

    def set_title(self, title: str) -> None:
        """Update the toggle label for this panel."""
        self._title = str(title or "Logs")
        self.toggle_button.setText(self._toggle_label())

    def set_max_lines(self, max_lines: int) -> None:
        """Keep more recent log lines in this panel's in-memory buffer."""
        self._handler.set_max_lines(max_lines)
        if self._visible:
            self.text_area.setPlainText("\n".join(self._handler.lines))
            self._scroll_to_bottom()

    def set_logger_prefixes(self, prefixes: tuple[str, ...]) -> None:
        """Restrict buffered records to the given logger-name prefixes."""
        self._handler._logger_prefixes = tuple(prefix for prefix in prefixes if prefix)

    def _toggle_label(self) -> str:
        """Return a stable ASCII label for the current collapsed state."""
        action = "Hide" if self._visible else "Show"
        return f"{action} {self._title}"

    def _build_ui(self) -> None:
        """Build the toggle button and text area."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(4)

        # Toggle button row
        btn_row = QHBoxLayout()
        self.toggle_button = QPushButton(self._toggle_label())
        self.toggle_button.setObjectName("Ghost")
        self.toggle_button.setFixedHeight(28)
        self.toggle_button.clicked.connect(self.toggle)
        btn_row.addWidget(self.toggle_button)

        self.clear_button = QPushButton("Clear")
        self.clear_button.setObjectName("Ghost")
        self.clear_button.setFixedHeight(28)
        self.clear_button.clicked.connect(self.clear)
        self.clear_button.setVisible(False)
        btn_row.addWidget(self.clear_button)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)

        # Log text area (starts hidden)
        self.text_area = QTextEdit()
        self.text_area.setReadOnly(True)
        self.text_area.setObjectName("LogPanel")
        self.text_area.setMaximumHeight(200)
        self.text_area.setVisible(False)
        self.text_area.setStyleSheet(
            "QTextEdit#LogPanel { "
            "  background: #0d1117; color: #c9d1d9; "
            "  font-family: 'Cascadia Code', 'Consolas', monospace; "
            "  font-size: 11px; border: 1px solid #30363d; border-radius: 6px; "
            "  padding: 6px; "
            "}"
        )
        layout.addWidget(self.text_area)

        # Connect the handler signal to append lines in real time
        self._handler.new_record.connect(self._append_line)

    def _attach_handler(self) -> None:
        """Attach the in-memory handler to the root logger."""
        root = logging.getLogger()
        if self._handler not in root.handlers:
            root.addHandler(self._handler)

    def _detach_handler(self) -> None:
        """Detach the handler from the root logger."""
        root = logging.getLogger()
        if self._handler in root.handlers:
            root.removeHandler(self._handler)

    def toggle(self) -> None:
        """Toggle the log panel visibility."""
        self._visible = not self._visible
        self.text_area.setVisible(self._visible)
        self.clear_button.setVisible(self._visible)
        self.toggle_button.setText(self._toggle_label())
        if self._visible:
            # Re-attach in case configure_logging removed us
            self._attach_handler()
            # Populate with buffered content
            self.text_area.setPlainText("\n".join(self._handler.lines))
            self._scroll_to_bottom()

    def clear(self) -> None:
        """Clear the log buffer and text area."""
        self._handler._buffer.clear()
        self.text_area.clear()

    def _append_line(self, line: str) -> None:
        """Append a new log line if the panel is visible."""
        if self._visible:
            self.text_area.append(line)
            self._scroll_to_bottom()

    def _scroll_to_bottom(self) -> None:
        """Scroll the text area to the bottom."""
        scrollbar = self.text_area.verticalScrollBar()
        if scrollbar:
            scrollbar.setValue(scrollbar.maximum())

    def destroy(self, *args: object, **kwargs: object) -> None:
        """Detach the handler on widget destruction."""
        self._detach_handler()
        super().destroy(*args, **kwargs)
