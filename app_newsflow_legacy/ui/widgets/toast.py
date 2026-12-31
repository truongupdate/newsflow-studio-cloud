"""Top-right toast notification overlay.

File: app/ui/widgets/toast.py
Purpose: Show transient, non-blocking notifications in the top-right corner of
    the host window whenever an action runs (page status/error messages, batch
    outcomes, etc.). Toasts stack vertically, cap the number visible, auto-
    dismiss after a delay, and dismiss on click. Colors follow the active theme
    via object names styled in the global stylesheet.
Author: NewsFlow AI Team
Date: 2026-06-01
"""

from __future__ import annotations

from enum import Enum

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import QLabel, QWidget

# Default visible lifetime (ms) before a toast auto-dismisses.
DEFAULT_TOAST_DURATION_MS = 3200

# Spacing (device-independent pixels) around and between toasts.
_MARGIN = 16
_GAP = 10
_MAX_WIDTH = 360
# Maximum number of toasts shown at once; older ones are trimmed.
_MAX_VISIBLE = 5


class ToastLevel(Enum):
    """Severity levels controlling a toast's themed object name."""

    INFO = "info"
    SUCCESS = "success"
    WARNING = "warning"
    ERROR = "error"

    @property
    def object_name(self) -> str:
        """Return the Qt object name used to theme this level."""
        return f"Toast_{self.value}"


class Toast(QLabel):
    """A single notification card that auto-dismisses after a delay.

    The toast is a styled :class:`QLabel`; its object name encodes the level so
    the global stylesheet can color it per theme. It emits :attr:`dismissed`
    exactly once when it goes away (timer elapsed, clicked, or ``dismiss()``).
    """

    #: Emitted with the toast itself exactly once when it is dismissed.
    dismissed = Signal(object)

    def __init__(
        self,
        message: str,
        level: ToastLevel = ToastLevel.INFO,
        *,
        duration_ms: int = DEFAULT_TOAST_DURATION_MS,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(message, parent)
        self.level = level
        self.duration_ms = int(duration_ms)
        self._dismissed = False

        self.setObjectName(level.object_name)
        self.setProperty("toastLevel", level.value)
        self.setWordWrap(True)
        self.setMaximumWidth(_MAX_WIDTH)
        self.setMargin(12)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.dismiss)

    def start(self) -> None:
        """Arm the auto-dismiss timer when a positive duration is configured."""
        if self.duration_ms > 0:
            self._timer.start(self.duration_ms)

    def dismiss(self) -> None:
        """Dismiss the toast, emitting :attr:`dismissed` exactly once."""
        if self._dismissed:
            return
        self._dismissed = True
        self._timer.stop()
        self.dismissed.emit(self)

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        """Dismiss immediately when the user clicks the toast."""
        self.dismiss()
        super().mousePressEvent(event)


class ToastManager(QObject):
    """Stack and position toasts in the top-right corner of a host widget.

    The manager parents toasts to the ``host`` widget, keeps them anchored to
    the top-right on resize/show via an event filter, caps the number visible,
    and removes each toast from :attr:`active_toasts` when it is dismissed.
    """

    def __init__(self, host: QWidget) -> None:
        super().__init__(host)
        self._host = host
        self.active_toasts: list[Toast] = []
        host.installEventFilter(self)

    # -- public API -------------------------------------------------------- #

    def info(self, message: str, *, duration_ms: int = DEFAULT_TOAST_DURATION_MS) -> Toast:
        """Show an info-level toast."""
        return self._show(message, ToastLevel.INFO, duration_ms)

    def success(self, message: str, *, duration_ms: int = DEFAULT_TOAST_DURATION_MS) -> Toast:
        """Show a success-level toast."""
        return self._show(message, ToastLevel.SUCCESS, duration_ms)

    def warning(self, message: str, *, duration_ms: int = DEFAULT_TOAST_DURATION_MS) -> Toast:
        """Show a warning-level toast."""
        return self._show(message, ToastLevel.WARNING, duration_ms)

    def error(self, message: str, *, duration_ms: int = DEFAULT_TOAST_DURATION_MS) -> Toast:
        """Show an error-level toast."""
        return self._show(message, ToastLevel.ERROR, duration_ms)

    # -- internals --------------------------------------------------------- #

    def _show(self, message: str, level: ToastLevel, duration_ms: int) -> Toast:
        text = " ".join(str(message or "").split())
        toast = Toast(text, level, duration_ms=duration_ms, parent=self._host)
        toast.dismissed.connect(self._on_dismissed)
        self.active_toasts.append(toast)
        self._trim_to_cap()
        self._relayout()
        toast.show()
        toast.start()
        return toast

    def _trim_to_cap(self) -> None:
        while len(self.active_toasts) > _MAX_VISIBLE:
            oldest = self.active_toasts[0]
            oldest.dismiss()

    def _on_dismissed(self, toast: object) -> None:
        if isinstance(toast, Toast) and toast in self.active_toasts:
            self.active_toasts.remove(toast)
            toast.hide()
            toast.deleteLater()
        self._relayout()

    def _relayout(self) -> None:
        width_host = self._host.width()
        y = _MARGIN
        for toast in self.active_toasts:
            toast.adjustSize()
            width = min(_MAX_WIDTH, max(toast.sizeHint().width(), 200))
            height = toast.sizeHint().height()
            x = max(_MARGIN, width_host - width - _MARGIN)
            toast.setGeometry(x, y, width, height)
            toast.raise_()
            y += height + _GAP

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # type: ignore[override]
        if watched is self._host and event.type() in (
            QEvent.Type.Resize,
            QEvent.Type.Show,
        ):
            self._relayout()
        return False
