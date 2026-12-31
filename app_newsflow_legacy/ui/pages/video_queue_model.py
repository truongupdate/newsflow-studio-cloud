"""Video Queue table model and item delegates.

File: app/ui/pages/video_queue_model.py
Purpose: Provide the data and presentation layer for the Video Queue table:
    a virtualized :class:`QAbstractTableModel` that holds flat
    :class:`~app.services.video_queue_service.VideoQueueItem` DTOs and supports
    incremental (paged) loading via ``canFetchMore``/``fetchMore`` so the view
    scales to 100k+ rows without materializing them all, plus custom delegates
    that paint a render-progress bar and colored status pills.
Author: NewsFlow AI Team — Content Generation stream
Date: 2026-05-31
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import IntEnum
from typing import Any, Protocol, cast

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QRect,
    Qt,
)
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPalette
from PySide6.QtWidgets import (
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
)

from app_newsflow_legacy.core.constants import RenderStatus, TikTokUploadStatus
from app_newsflow_legacy.core.i18n import tr
from app_newsflow_legacy.services.video_queue_service import VideoQueueItem

__all__ = [
    "ITEM_ROLE",
    "Column",
    "ProgressBarDelegate",
    "StatusPillDelegate",
    "VideoQueueTableModel",
]

# Custom item-data role exposing the underlying VideoQueueItem to delegates.
ITEM_ROLE = int(Qt.ItemDataRole.UserRole) + 1


class _StyledOption(Protocol):
    """Typed view of the runtime attributes on a ``QStyleOptionViewItem``.

    PySide6's bundled type stubs declare ``QStyleOption`` (the base of
    ``QStyleOptionViewItem``) without its data members, so attribute access on
    the option fails ``mypy --strict`` even though the members exist at runtime.
    Delegates cast their option to this protocol via :func:`_opt` to access the
    fields they paint with, keeping the type checker satisfied without scattering
    per-line ignores.
    """

    state: QStyle.StateFlag
    rect: QRect
    palette: QPalette
    fontMetrics: QFontMetrics  # noqa: N815 - mirrors the Qt attribute name


def _opt(option: QStyleOptionViewItem) -> _StyledOption:
    """Return the option typed as :class:`_StyledOption` for painting access."""
    return cast(_StyledOption, option)


class Column(IntEnum):
    """Logical column order for the Video Queue table."""

    THUMBNAIL = 0
    TITLE = 1
    SOURCE_ARTICLE = 2
    SOURCE = 3
    CATEGORY = 4
    DURATION = 5
    TEMPLATE = 6
    VOICE = 7
    RESOLUTION = 8
    RENDER_PROGRESS = 9
    RENDER_STATUS = 10
    PUBLISH_STATUS = 11
    CREATED = 12
    COMPLETED = 13


# Column header translation keys keyed by logical index.
_HEADER_KEYS: dict[Column, str] = {
    Column.THUMBNAIL: "",
    Column.TITLE: "video_queue.col_title",
    Column.SOURCE_ARTICLE: "video_queue.col_source_article",
    Column.SOURCE: "video_queue.col_source",
    Column.CATEGORY: "video_queue.col_category",
    Column.DURATION: "video_queue.col_duration",
    Column.TEMPLATE: "video_queue.col_template",
    Column.VOICE: "video_queue.col_voice",
    Column.RESOLUTION: "video_queue.col_resolution",
    Column.RENDER_PROGRESS: "video_queue.col_render_progress",
    Column.RENDER_STATUS: "video_queue.col_render_status",
    Column.PUBLISH_STATUS: "video_queue.col_publish_status",
    Column.CREATED: "video_queue.col_created",
    Column.COMPLETED: "video_queue.col_completed",
}

def render_status_label(status: RenderStatus) -> str:
    """Return a translated render-status label."""
    key = f"render_status.{status.value}"
    label = tr(key)
    return status.label if label == key else label

def tiktok_upload_status_label(status: TikTokUploadStatus) -> str:
    """Return a translated TikTok upload-status label."""
    key = f"tiktok_upload_status.{status.value}"
    label = tr(key)
    return status.label if label == key else label

# Sensible default widths (px) used when no saved header state exists.
DEFAULT_COLUMN_WIDTHS: dict[int, int] = {
    Column.THUMBNAIL: 72,
    Column.TITLE: 260,
    Column.SOURCE_ARTICLE: 220,
    Column.SOURCE: 110,
    Column.CATEGORY: 100,
    Column.DURATION: 80,
    Column.TEMPLATE: 120,
    Column.VOICE: 130,
    Column.RESOLUTION: 100,
    Column.RENDER_PROGRESS: 150,
    Column.RENDER_STATUS: 150,
    Column.PUBLISH_STATUS: 130,
    Column.CREATED: 140,
    Column.COMPLETED: 140,
}


@dataclass(frozen=True)
class StatusColors:
    """Foreground/background pair for a status pill."""

    fg: str
    bg: str


# Render-status pill colors (dark-theme friendly, tuned per stage).
_RENDER_STATUS_COLORS: dict[RenderStatus, StatusColors] = {
    RenderStatus.PENDING: StatusColors("#cbd5e1", "#334155"),
    RenderStatus.PREPARING: StatusColors("#e0f2fe", "#0369a1"),
    RenderStatus.SUMMARIZING: StatusColors("#e0f2fe", "#0369a1"),
    RenderStatus.GENERATING_SCRIPT: StatusColors("#ede9fe", "#6d28d9"),
    RenderStatus.GENERATING_VOICE: StatusColors("#ede9fe", "#6d28d9"),
    RenderStatus.GENERATING_SUBTITLES: StatusColors("#ede9fe", "#6d28d9"),
    RenderStatus.COLLECTING_ASSETS: StatusColors("#fef9c3", "#a16207"),
    RenderStatus.RENDERING: StatusColors("#fde68a", "#b45309"),
    RenderStatus.DONE: StatusColors("#dcfce7", "#15803d"),
    RenderStatus.FAILED: StatusColors("#fee2e2", "#b91c1c"),
}

# TikTok-upload status pill colors.
_PUBLISH_STATUS_COLORS: dict[TikTokUploadStatus, StatusColors] = {
    TikTokUploadStatus.PENDING: StatusColors("#cbd5e1", "#334155"),
    TikTokUploadStatus.SCHEDULED: StatusColors("#e0f2fe", "#0369a1"),
    TikTokUploadStatus.UPLOADING: StatusColors("#fde68a", "#b45309"),
    TikTokUploadStatus.SUCCESS: StatusColors("#dcfce7", "#15803d"),
    TikTokUploadStatus.FAILED: StatusColors("#fee2e2", "#b91c1c"),
    TikTokUploadStatus.CANCELLED: StatusColors("#e5e7eb", "#4b5563"),
}


def _format_dt(value: datetime | None) -> str:
    """Render a timestamp as ``YYYY-MM-DD HH:MM`` (empty when None)."""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    return ""


def _format_duration(value: float | None) -> str:
    """Render a duration in seconds as ``Xs`` (em dash when None)."""
    if isinstance(value, int | float):
        return f"{int(value)}s"
    return "—"


class VideoQueueTableModel(QAbstractTableModel):
    """Virtualized table model holding :class:`VideoQueueItem` rows.

    The model keeps a contiguous list of loaded rows and exposes incremental
    loading through :meth:`canFetchMore`/:meth:`fetchMore`: the view requests
    the next page only when the user scrolls near the end, so memory stays
    bounded regardless of the total queue size. Call :meth:`set_total` with the
    backend's total count and feed pages via :meth:`append_items`.
    """

    def __init__(self, parent: QObject | None = None) -> None:
        """Initialize an empty model."""
        super().__init__(parent)
        self._items: list[VideoQueueItem] = []
        self._total = 0

    # --- Qt model interface ---

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:
        """Return the number of currently loaded rows."""
        if parent.isValid():
            return 0
        return len(self._items)

    def columnCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:
        """Return the fixed number of columns."""
        if parent.isValid():
            return 0
        return len(Column)

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        """Return header label text for horizontal sections."""
        if (
            orientation == Qt.Orientation.Horizontal
            and role == Qt.ItemDataRole.DisplayRole
            and 0 <= section < len(Column)
        ):
            key = _HEADER_KEYS[Column(section)]
            return tr(key) if key else ""
        return None

    def refresh_headers(self) -> None:
        """Notify attached views that translated header labels changed."""
        last = len(Column) - 1
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, last)

    def data(
        self,
        index: QModelIndex | QPersistentModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        """Return the data for a cell and role."""
        if not index.isValid() or not 0 <= index.row() < len(self._items):
            return None
        item = self._items[index.row()]
        column = Column(index.column())

        if role == ITEM_ROLE:
            return item
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return self._alignment(column)
        if role == Qt.ItemDataRole.ToolTipRole:
            return self._tooltip(item, column)
        if role == Qt.ItemDataRole.DisplayRole:
            return self._display(item, column)
        return None

    def flags(self, index: QModelIndex | QPersistentModelIndex) -> Qt.ItemFlag:
        """Return item flags (rows are selectable and enabled, not editable)."""
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

    # --- Incremental loading ---

    def canFetchMore(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> bool:
        """Return whether more rows can be lazily loaded."""
        if parent.isValid():
            return False
        return len(self._items) < self._total

    def fetchMore(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> None:
        """Signal the controller to load the next page.

        The model itself does not perform I/O; it emits :attr:`page_requested`
        via the owning page, which fetches the next page on a worker and calls
        :meth:`append_items`. This keeps the model free of repository
        dependencies (Clean Architecture).
        """
        # No-op here; the page connects to the view's verticalScrollBar and
        # drives pagination. fetchMore is kept so QTableView's built-in
        # scroll-triggered prefetch does not duplicate-load.
        return None

    # --- Mutation API ---

    def set_total(self, total: int) -> None:
        """Set the backend's total row count (drives ``canFetchMore``)."""
        self._total = max(0, int(total))

    @property
    def total(self) -> int:
        """Return the backend total row count."""
        return self._total

    @property
    def loaded_count(self) -> int:
        """Return the number of rows currently loaded into the model."""
        return len(self._items)

    def reset_items(self, items: Sequence[VideoQueueItem], *, total: int | None = None) -> None:
        """Replace all rows with a fresh page (used on refresh/filter change).

        Args:
            items: The first page of items.
            total: Optional backend total; defaults to ``len(items)``.
        """
        self.beginResetModel()
        self._items = list(items)
        self._total = int(total) if total is not None else len(self._items)
        self.endResetModel()

    def append_items(self, items: Sequence[VideoQueueItem]) -> None:
        """Append a page of items to the end of the model.

        Args:
            items: The next page of items (may be empty).
        """
        if not items:
            return
        start = len(self._items)
        end = start + len(items) - 1
        self.beginInsertRows(QModelIndex(), start, end)
        self._items.extend(items)
        self.endInsertRows()

    def item_at(self, row: int) -> VideoQueueItem | None:
        """Return the item at a row, or None when out of range."""
        if 0 <= row < len(self._items):
            return self._items[row]
        return None

    def update_item(self, item: VideoQueueItem) -> bool:
        """Replace a loaded row matching ``item.id`` and emit dataChanged.

        Args:
            item: The updated item.

        Returns:
            True if a matching row was found and updated.
        """
        for row, existing in enumerate(self._items):
            if existing.id == item.id:
                self._items[row] = item
                left = self.index(row, 0)
                right = self.index(row, len(Column) - 1)
                self.dataChanged.emit(left, right)
                return True
        return False

    def remove_item(self, video_id: int) -> bool:
        """Remove a loaded row by video id.

        Args:
            video_id: The id to remove.

        Returns:
            True if a row was removed.
        """
        for row, existing in enumerate(self._items):
            if existing.id == video_id:
                self.beginRemoveRows(QModelIndex(), row, row)
                del self._items[row]
                self._total = max(0, self._total - 1)
                self.endRemoveRows()
                return True
        return False

    # --- Presentation helpers ---

    @staticmethod
    def _alignment(column: Column) -> int:
        """Return the text alignment flag for a column."""
        left_cols = {Column.TITLE, Column.SOURCE_ARTICLE}
        if column in left_cols:
            return int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        return int(Qt.AlignmentFlag.AlignCenter)

    @staticmethod
    def _display(item: VideoQueueItem, column: Column) -> str:
        """Return the display string for a cell."""
        if column == Column.THUMBNAIL:
            return ""
        if column == Column.TITLE:
            return item.title
        if column == Column.SOURCE_ARTICLE:
            return item.article_title
        if column == Column.SOURCE:
            return item.source_name
        if column == Column.CATEGORY:
            return item.category
        if column == Column.DURATION:
            return _format_duration(item.duration_sec)
        if column == Column.TEMPLATE:
            return item.template
        if column == Column.VOICE:
            return item.voice_label
        if column == Column.RESOLUTION:
            return item.resolution
        if column == Column.RENDER_PROGRESS:
            return ""  # painted by the delegate
        if column == Column.RENDER_STATUS:
            return ""  # painted by the delegate
        if column == Column.PUBLISH_STATUS:
            return ""  # painted by the delegate
        if column == Column.CREATED:
            return _format_dt(item.created_at)
        if column == Column.COMPLETED:
            return _format_dt(item.completed_at)
        return ""

    @staticmethod
    def _tooltip(item: VideoQueueItem, column: Column) -> str:
        """Return a tooltip for a cell."""
        if column in (Column.TITLE, Column.SOURCE_ARTICLE):
            return item.article_title or item.title
        if column == Column.RENDER_PROGRESS:
            return f"{item.progress_percent}% — {render_status_label(item.render_status)}"
        if column == Column.RENDER_STATUS:
            return render_status_label(item.render_status)
        if column == Column.PUBLISH_STATUS:
            platforms = ", ".join(item.publish.platforms)
            label = tiktok_upload_status_label(item.publish.status)
            return f"{label}{(' — ' + platforms) if platforms else ''}"
        return ""


class ProgressBarDelegate(QStyledItemDelegate):
    """Paint a render-progress bar with a percentage label."""

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        """Render a rounded progress bar for the render-progress column."""
        item = index.data(ITEM_ROLE)
        if not isinstance(item, VideoQueueItem):
            super().paint(painter, option, index)
            return

        opt = _opt(option)
        if opt.state & QStyle.StateFlag.State_Selected:
            painter.fillRect(opt.rect, opt.palette.highlight())

        rect = opt.rect.adjusted(8, 6, -8, -6)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # Track.
        track = QColor("#1f2937")
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track)
        painter.drawRoundedRect(rect, 5, 5)

        # Fill.
        fraction = max(0.0, min(1.0, item.render_progress))
        if fraction > 0:
            fill_color = (
                QColor("#ef4444")
                if item.render_status == RenderStatus.FAILED
                else QColor("#22c55e")
                if item.render_status == RenderStatus.DONE
                else QColor("#3b82f6")
            )
            fill_rect = QRect(rect)
            fill_rect.setWidth(int(rect.width() * fraction))
            painter.setBrush(fill_color)
            painter.drawRoundedRect(fill_rect, 5, 5)

        # Percentage label.
        painter.setPen(QColor("#e6e9ef"))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, f"{item.progress_percent}%")
        painter.restore()


class StatusPillDelegate(QStyledItemDelegate):
    """Paint a colored, rounded status pill for render/publish status columns."""

    def __init__(self, *, publish: bool = False, parent: QObject | None = None) -> None:
        """Initialize the delegate.

        Args:
            publish: When True, paint the publish status; otherwise the render
                status.
            parent: Optional Qt parent.
        """
        super().__init__(parent)
        self._publish = publish

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        """Render the status pill."""
        item = index.data(ITEM_ROLE)
        if not isinstance(item, VideoQueueItem):
            super().paint(painter, option, index)
            return

        opt = _opt(option)
        if opt.state & QStyle.StateFlag.State_Selected:
            painter.fillRect(opt.rect, opt.palette.highlight())

        if self._publish:
            colors = _PUBLISH_STATUS_COLORS.get(
                item.publish.status, StatusColors("#cbd5e1", "#334155")
            )
            text = tiktok_upload_status_label(item.publish.status)
        else:
            colors = _RENDER_STATUS_COLORS.get(
                item.render_status, StatusColors("#cbd5e1", "#334155")
            )
            text = render_status_label(item.render_status)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        fm = opt.fontMetrics
        text_width = fm.horizontalAdvance(text)
        pill_width = min(opt.rect.width() - 12, text_width + 24)
        pill_height = min(opt.rect.height() - 10, fm.height() + 8)
        pill = QRect(0, 0, max(pill_width, 24), max(pill_height, 18))
        pill.moveCenter(opt.rect.center())

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(colors.bg))
        painter.drawRoundedRect(pill, pill.height() / 2, pill.height() / 2)
        painter.setPen(QColor(colors.fg))
        painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()
