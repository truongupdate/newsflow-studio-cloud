"""News Feed table model and item delegates.

File: app/ui/pages/news_feed_model.py
Purpose: Provide the data and presentation layer for the News Feed table: a
    virtualized :class:`QAbstractTableModel` that holds flat
    :class:`~app.services.news_feed_service.ArticleFeedItem` DTOs and supports
    incremental (paged) loading via ``canFetchMore``/``fetchMore`` so the view
    scales to 100k+ rows without materializing them all, plus custom delegates
    that paint a thumbnail, colored status pills, and a viral-score meter.
Author: NewsFlow AI Team — Ingestion stream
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
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import QStyle, QStyledItemDelegate, QStyleOptionViewItem

from app_newsflow_legacy.core.constants import ArticleStatus, category_display
from app_newsflow_legacy.core.i18n import tr
from app_newsflow_legacy.services.news_feed_service import ArticleFeedItem

__all__ = [
    "DEFAULT_COLUMN_WIDTHS",
    "ITEM_ROLE",
    "Column",
    "NewsFeedTableModel",
    "StatusPillDelegate",
    "ThumbnailDelegate",
    "ViralScoreDelegate",
]

# Custom item-data role exposing the underlying ArticleFeedItem to delegates.
ITEM_ROLE = int(Qt.ItemDataRole.UserRole) + 1


class _StyledOption(Protocol):
    """Typed view of the runtime attributes on a ``QStyleOptionViewItem``.

    PySide6's bundled type stubs declare ``QStyleOption`` (the base of
    ``QStyleOptionViewItem``) without its data members, so attribute access on
    the option fails ``mypy --strict`` even though the members exist at runtime.
    Delegates cast their option via :func:`_opt` to access the fields they paint
    with, keeping the type checker satisfied without per-line ignores.
    """

    state: QStyle.StateFlag
    rect: QRect
    palette: QPalette
    fontMetrics: QFontMetrics  # noqa: N815 - mirrors the Qt attribute name


def _opt(option: QStyleOptionViewItem) -> _StyledOption:
    """Return the option typed as :class:`_StyledOption` for painting access."""
    return cast(_StyledOption, option)


class Column(IntEnum):
    """Logical column order for the News Feed table."""

    ID = 0
    THUMBNAIL = 1
    TITLE = 2
    SOURCE = 3
    CATEGORY = 4
    LANGUAGE = 5
    VIRAL = 6
    STATUS = 7
    PUBLISHED = 8
    CREATED = 9


# Column header translation keys keyed by logical index.
_HEADER_KEYS: dict[Column, str] = {
    Column.ID: "news_feed.col_id",
    Column.THUMBNAIL: "",
    Column.TITLE: "news_feed.col_title",
    Column.SOURCE: "news_feed.col_source",
    Column.CATEGORY: "news_feed.col_category",
    Column.LANGUAGE: "news_feed.col_language",
    Column.VIRAL: "news_feed.col_viral",
    Column.STATUS: "news_feed.col_status",
    Column.PUBLISHED: "news_feed.col_published",
    Column.CREATED: "news_feed.col_created",
}

def article_status_label(status: ArticleStatus) -> str:
    """Return the translated display label for an article status."""
    return tr(f"article_status.{status.value}")

# Sensible default widths (px) used when no saved header state exists.
DEFAULT_COLUMN_WIDTHS: dict[int, int] = {
    Column.ID: 56,
    Column.THUMBNAIL: 72,
    Column.TITLE: 380,
    Column.SOURCE: 130,
    Column.CATEGORY: 110,
    Column.LANGUAGE: 64,
    Column.VIRAL: 120,
    Column.STATUS: 130,
    Column.PUBLISHED: 140,
    Column.CREATED: 140,
}

# Columns the view may sort on, mapped to the ``Article`` ORM column name.
SORTABLE_COLUMNS: dict[Column, str] = {
    Column.ID: "id",
    Column.TITLE: "title",
    Column.SOURCE: "source_id",
    Column.CATEGORY: "category",
    Column.LANGUAGE: "language",
    Column.VIRAL: "opportunity_score",
    Column.STATUS: "status",
    Column.PUBLISHED: "publish_date",
    Column.CREATED: "created_at",
}


@dataclass(frozen=True)
class StatusColors:
    """Foreground/background pair for a status pill."""

    fg: str
    bg: str


# Article-status pill colors (dark-theme friendly, tuned per pipeline stage).
_STATUS_COLORS: dict[ArticleStatus, StatusColors] = {
    ArticleStatus.NEW: StatusColors("#bfdbfe", "#1e3a8a"),
    ArticleStatus.EXTRACTED: StatusColors("#e0f2fe", "#0369a1"),
    ArticleStatus.SCORED: StatusColors("#ede9fe", "#6d28d9"),
    ArticleStatus.APPROVED_FOR_RENDER: StatusColors("#dcfce7", "#15803d"),
    ArticleStatus.LOW_VIRAL_SCORE: StatusColors("#fde68a", "#92400e"),
    ArticleStatus.SCRIPTED: StatusColors("#ede9fe", "#6d28d9"),
    ArticleStatus.RENDERED: StatusColors("#cffafe", "#0e7490"),
    ArticleStatus.PUBLISHED: StatusColors("#dcfce7", "#166534"),
    ArticleStatus.ARCHIVED: StatusColors("#e2e8f0", "#475569"),
}
_NEUTRAL_COLORS = StatusColors("#cbd5e1", "#334155")


def _format_dt(value: datetime | None) -> str:
    """Render a timestamp as ``YYYY-MM-DD HH:MM`` (empty when None)."""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    return ""


class NewsFeedTableModel(QAbstractTableModel):
    """Virtualized table model holding :class:`ArticleFeedItem` rows.

    The model keeps a contiguous list of loaded rows and exposes incremental
    loading through :meth:`canFetchMore`/:meth:`fetchMore`: the owning page
    requests the next page only when the user scrolls near the end, so memory
    stays bounded regardless of the total feed size. Call :meth:`reset_items`
    with the first page (and the backend total) and feed later pages via
    :meth:`append_items`. A cache of decoded thumbnails (keyed by row id) is
    applied through :meth:`set_thumbnail`.
    """

    def __init__(self, parent: QObject | None = None) -> None:
        """Initialize an empty model."""
        super().__init__(parent)
        self._items: list[ArticleFeedItem] = []
        self._total = 0
        self._thumbnails: dict[int, QPixmap] = {}
        self._checked_ids: set[int] = set()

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
        if role == Qt.ItemDataRole.CheckStateRole and column == Column.ID:
            return (
                Qt.CheckState.Checked
                if item.id in self._checked_ids
                else Qt.CheckState.Unchecked
            )
        if role == Qt.ItemDataRole.DecorationRole and column == Column.THUMBNAIL:
            return self._thumbnails.get(item.id)
        if role == Qt.ItemDataRole.DisplayRole:
            return self._display(item, column)
        return None

    def flags(self, index: QModelIndex | QPersistentModelIndex) -> Qt.ItemFlag:
        """Return item flags (rows are selectable and enabled, not editable)."""
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if index.column() == int(Column.ID):
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        return flags

    def setData(
        self,
        index: QModelIndex | QPersistentModelIndex,
        value: Any,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        """Update checkbox selection state for the ID column."""
        if (
            role != Qt.ItemDataRole.CheckStateRole
            or not index.isValid()
            or index.column() != int(Column.ID)
            or not 0 <= index.row() < len(self._items)
        ):
            return False
        article_id = self._items[index.row()].id
        raw_value = getattr(value, "value", value)
        checked = value == Qt.CheckState.Checked or raw_value == Qt.CheckState.Checked.value
        if checked:
            self._checked_ids.add(article_id)
        else:
            self._checked_ids.discard(article_id)
        self.dataChanged.emit(index, index, [Qt.ItemDataRole.CheckStateRole])
        return True

    # --- Incremental loading ---

    def canFetchMore(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> bool:
        """Return whether more rows can be lazily loaded."""
        if parent.isValid():
            return False
        return len(self._items) < self._total

    def fetchMore(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> None:
        """No-op; the page drives pagination via the scrollbar.

        Keeping this present (but inert) stops QTableView's built-in prefetch
        from duplicate-loading while the page coordinates page fetches on a
        background worker (Clean Architecture: the model owns no I/O).
        """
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

    def reset_items(
        self, items: Sequence[ArticleFeedItem], *, total: int | None = None
    ) -> None:
        """Replace all rows with a fresh page (used on refresh/filter change).

        Args:
            items: The first page of items.
            total: Optional backend total; defaults to ``len(items)``.
        """
        self.beginResetModel()
        self._items = list(items)
        self._total = int(total) if total is not None else len(self._items)
        self._thumbnails.clear()
        self._checked_ids.clear()
        self.endResetModel()

    def append_items(self, items: Sequence[ArticleFeedItem]) -> None:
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

    def item_at(self, row: int) -> ArticleFeedItem | None:
        """Return the item at a row, or None when out of range."""
        if 0 <= row < len(self._items):
            return self._items[row]
        return None

    def checked_items(self) -> list[ArticleFeedItem]:
        """Return checked rows in their visible table order."""
        return [item for item in self._items if item.id in self._checked_ids]

    def checked_ids(self) -> list[int]:
        """Return checked article IDs in their visible table order."""
        return [item.id for item in self.checked_items()]

    def check_all_loaded(self) -> None:
        """Check every currently loaded row."""
        if not self._items:
            return
        self._checked_ids = {item.id for item in self._items}
        top = self.index(0, int(Column.ID))
        bottom = self.index(len(self._items) - 1, int(Column.ID))
        self.dataChanged.emit(top, bottom, [Qt.ItemDataRole.CheckStateRole])

    def clear_checks(self) -> None:
        """Uncheck all rows."""
        if not self._checked_ids:
            return
        self._checked_ids.clear()
        # Notify the view to repaint the checkbox column.
        if self._items:
            top = self.index(0, int(Column.ID))
            bottom = self.index(len(self._items) - 1, int(Column.ID))
            self.dataChanged.emit(top, bottom, [Qt.ItemDataRole.CheckStateRole])

    def set_thumbnail(self, article_id: int, pixmap: QPixmap) -> None:
        """Attach a decoded thumbnail to a loaded row and repaint it.

        Args:
            article_id: The article id the pixmap belongs to.
            pixmap: The decoded thumbnail pixmap.
        """
        if pixmap.isNull():
            return
        self._thumbnails[article_id] = pixmap
        for row, item in enumerate(self._items):
            if item.id == article_id:
                cell = self.index(row, int(Column.THUMBNAIL))
                self.dataChanged.emit(cell, cell, [Qt.ItemDataRole.DecorationRole])
                break

    def rows_missing_thumbnails(self) -> list[ArticleFeedItem]:
        """Return loaded items that have a thumbnail URL but no decoded pixmap."""
        return [
            item
            for item in self._items
            if item.thumbnail and item.id not in self._thumbnails
        ]

    # --- Presentation helpers ---

    @staticmethod
    def _alignment(column: Column) -> int:
        """Return the text alignment flag for a column."""
        if column == Column.TITLE:
            return int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        return int(Qt.AlignmentFlag.AlignCenter)

    @staticmethod
    def _display(item: ArticleFeedItem, column: Column) -> str:
        """Return the display string for a cell."""
        if column == Column.ID:
            return str(item.id)
        if column == Column.THUMBNAIL:
            return ""  # painted by the delegate
        if column == Column.TITLE:
            return item.title
        if column == Column.SOURCE:
            return item.source_name
        if column == Column.CATEGORY:
            return category_display(item.category) or "—"
        if column == Column.LANGUAGE:
            return item.language.upper() if item.language else "—"
        if column == Column.VIRAL:
            return ""  # painted by the delegate
        if column == Column.STATUS:
            return ""  # painted by the delegate
        if column == Column.PUBLISHED:
            return _format_dt(item.published_at)
        if column == Column.CREATED:
            return _format_dt(item.created_at)
        return ""

    @staticmethod
    def _tooltip(item: ArticleFeedItem, column: Column) -> str:
        """Return a tooltip for a cell."""
        if column == Column.TITLE:
            return item.summary or item.title
        if column == Column.VIRAL:
            score = item.opportunity_percent
            if score is None:
                score = item.viral_percent
                return (
                    tr("news_feed.tooltip_not_scored")
                    if score is None
                    else tr("news_feed.tooltip_viral_score", score=score)
                )
            return tr("news_feed.tooltip_opportunity_score", score=score) + (
                f"\n{item.opportunity_rationale}" if item.opportunity_rationale else ""
            )
        if column == Column.STATUS:
            return article_status_label(item.status)
        if column == Column.SOURCE:
            return item.rss_source or item.source_name
        return ""


class ThumbnailDelegate(QStyledItemDelegate):
    """Paint an article's thumbnail (or a placeholder glyph) in a rounded box."""

    def __init__(self, *, placeholder: str = "#222734", parent: QObject | None = None) -> None:
        """Initialize the delegate.

        Args:
            placeholder: Background color used when no thumbnail is available.
            parent: Optional Qt parent.
        """
        super().__init__(parent)
        self._placeholder = placeholder

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        """Render the thumbnail or a placeholder box."""
        opt = _opt(option)
        if opt.state & QStyle.StateFlag.State_Selected:
            painter.fillRect(opt.rect, opt.palette.highlight())

        rect = opt.rect.adjusted(6, 5, -6, -5)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        pixmap = index.data(Qt.ItemDataRole.DecorationRole)
        if isinstance(pixmap, QPixmap) and not pixmap.isNull():
            scaled = pixmap.scaled(
                rect.size(),
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            # Center-crop the scaled pixmap into the cell rect.
            x = rect.x() - (scaled.width() - rect.width()) // 2
            y = rect.y() - (scaled.height() - rect.height()) // 2
            painter.setClipRect(rect)
            painter.drawPixmap(x, y, scaled)
            painter.setClipping(False)
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(self._placeholder))
            painter.drawRoundedRect(rect, 6, 6)
            painter.setPen(QColor("#5b6573"))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "IMG")
        painter.restore()


class StatusPillDelegate(QStyledItemDelegate):
    """Paint a colored, rounded status pill for the article-status column."""

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        """Render the status pill."""
        item = index.data(ITEM_ROLE)
        if not isinstance(item, ArticleFeedItem):
            super().paint(painter, option, index)
            return

        opt = _opt(option)
        if opt.state & QStyle.StateFlag.State_Selected:
            painter.fillRect(opt.rect, opt.palette.highlight())

        colors = _STATUS_COLORS.get(item.status, _NEUTRAL_COLORS)
        text = article_status_label(item.status)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        fm = opt.fontMetrics
        text_width = fm.horizontalAdvance(text)
        pill_width = min(opt.rect.width() - 12, text_width + 22)
        pill_height = min(opt.rect.height() - 10, fm.height() + 7)
        pill = QRect(0, 0, max(pill_width, 24), max(pill_height, 18))
        pill.moveCenter(opt.rect.center())

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(colors.bg))
        painter.drawRoundedRect(pill, pill.height() / 2, pill.height() / 2)
        painter.setPen(QColor(colors.fg))
        painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()


class ViralScoreDelegate(QStyledItemDelegate):
    """Paint a compact horizontal meter with the viral score percentage."""

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        """Render the viral-score meter."""
        item = index.data(ITEM_ROLE)
        if not isinstance(item, ArticleFeedItem):
            super().paint(painter, option, index)
            return

        opt = _opt(option)
        if opt.state & QStyle.StateFlag.State_Selected:
            painter.fillRect(opt.rect, opt.palette.highlight())

        score = item.opportunity_percent
        if score is None:
            score = item.viral_percent
        if score is None:
            painter.save()
            painter.setPen(QColor("#5b6573"))
            painter.drawText(opt.rect, Qt.AlignmentFlag.AlignCenter, "—")
            painter.restore()
            return

        rect = opt.rect.adjusted(10, 9, -10, -9)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # Track.
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#1f2937"))
        painter.drawRoundedRect(rect, 5, 5)

        # Fill, colored by score band.
        fraction = max(0.0, min(1.0, score / 100.0))
        if fraction > 0:
            if score >= 70:
                fill = QColor("#22c55e")
            elif score >= 40:
                fill = QColor("#f59e0b")
            else:
                fill = QColor("#ef4444")
            fill_rect = QRect(rect)
            fill_rect.setWidth(int(rect.width() * fraction))
            painter.setBrush(fill)
            painter.drawRoundedRect(fill_rect, 5, 5)

        painter.setPen(QColor("#e6e9ef"))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, str(score))
        painter.restore()
