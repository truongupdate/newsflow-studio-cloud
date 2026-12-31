"""Persistent table header state.

File: app/ui/widgets/table_state.py
Purpose: Make a :class:`QTableView`'s column widths interactive, draggable, and
    durable. Columns can be resized by dragging the header dividers, a double
    click auto-fits a column to its contents, and the full header layout
    (column widths and order) is saved to :class:`QSettings` on change and
    restored on the next launch — fixing the broken/non-persistent column resize
    behavior of the old queue table.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from PySide6.QtCore import QByteArray, QObject, QSettings, QTimer
from PySide6.QtWidgets import QHeaderView, QTableView

from app_newsflow_legacy.core.logging import get_logger

logger = get_logger(__name__)

__all__ = ["QSETTINGS_APP", "QSETTINGS_ORG", "HeaderStatePersister"]

# QSettings identity (also used by other view-state persisters).
QSETTINGS_ORG = "NewsFlowAI"
QSETTINGS_APP = "Desktop"

# Debounce window (ms) so a burst of resize events writes settings once.
_SAVE_DEBOUNCE_MS = 300


class HeaderStatePersister(QObject):
    """Persist and restore a table view's horizontal header layout.

    The persister installs an interactive resize mode (each column draggable),
    enables double-click auto-fit, and saves the header state to QSettings under
    a stable key whenever the user resizes or reorders a column. Call
    :meth:`restore` after the model has its columns so saved widths reapply.
    """

    def __init__(
        self,
        view: QTableView,
        *,
        key: str,
        default_widths: dict[int, int] | None = None,
        parent: QObject | None = None,
    ) -> None:
        """Initialize and wire the persister to a view's header.

        Args:
            view: The table view whose header is managed.
            key: A stable settings key (e.g. ``"video_queue/header"``).
            default_widths: Optional per-column default widths applied when no
                saved state exists.
            parent: Optional Qt parent.
        """
        super().__init__(parent or view)
        self._view = view
        self._key = key
        self._defaults = dict(default_widths or {})
        self._settings = QSettings(QSETTINGS_ORG, QSETTINGS_APP)
        self._restored = False

        header = view.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionsMovable(True)
        header.setStretchLastSection(False)
        header.setCascadingSectionResizes(False)
        header.setMinimumSectionSize(48)

        # Debounced save on any geometry/order change.
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(_SAVE_DEBOUNCE_MS)
        self._save_timer.timeout.connect(self._save)

        header.sectionResized.connect(self._schedule_save)
        header.sectionMoved.connect(self._schedule_save)
        header.sectionDoubleClicked.connect(self._auto_fit)

    def _schedule_save(self, *_args: object) -> None:
        """Schedule a debounced save of the header state."""
        if self._restored:
            self._save_timer.start()

    def _save(self) -> None:
        """Write the current header state to settings."""
        try:
            state = self._view.horizontalHeader().saveState()
            self._settings.setValue(self._key, state)
        except Exception as exc:  # pragma: no cover - settings backend failure
            logger.warning("Failed to save header state for %s: %s", self._key, exc)

    def restore(self) -> bool:
        """Restore saved header state, or apply defaults when none exists.

        Returns:
            True if a previously saved state was restored, False if defaults
            (or nothing) were applied.
        """
        header = self._view.horizontalHeader()
        raw = self._settings.value(self._key)
        restored = False
        if isinstance(raw, QByteArray) and not raw.isEmpty():
            restored = bool(header.restoreState(raw))
        elif isinstance(raw, bytes | bytearray) and raw:
            restored = bool(header.restoreState(QByteArray(bytes(raw))))

        if not restored:
            self._apply_defaults()
        self._restored = True
        return restored

    def _apply_defaults(self) -> None:
        """Apply the configured default column widths."""
        model = self._view.model()
        column_count = model.columnCount() if model is not None else 0
        for column, width in self._defaults.items():
            if 0 <= column < column_count:
                self._view.setColumnWidth(column, width)

    def _auto_fit(self, column: int) -> None:
        """Auto-fit a column to its contents on header double-click.

        Args:
            column: The logical column index to resize.
        """
        self._view.resizeColumnToContents(column)
        self._schedule_save()

    def reset(self) -> None:
        """Clear the saved state and reapply default widths."""
        self._settings.remove(self._key)
        self._apply_defaults()
