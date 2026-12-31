"""Dashboard page with operational pipeline metrics and filters."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import datetime, time, timedelta
from enum import Enum
from math import ceil
from typing import Any

from PySide6.QtCore import QDate, QPointF, QRectF, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDateEdit,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app_newsflow_legacy.core.constants import ArticleStatus, RenderStatus
from app_newsflow_legacy.core.i18n import tr
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.dashboard_service import (
    DashboardChartPoint,
    DashboardFilters,
    DashboardService,
    DashboardSnapshot,
)
from app_newsflow_legacy.ui.pages.base_page import BasePage
from app_newsflow_legacy.ui.theme.controller import current_palette

logger = get_logger(__name__)


class StatCard(QFrame):
    """A compact metric card showing a label and value."""

    def __init__(self, title: str, value: str = "0", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Surface")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(4)

        self._title_label = QLabel(title)
        self._title_label.setObjectName("Muted")
        self._value_label = QLabel(value)
        font = self._value_label.font()
        font.setPointSize(font.pointSize() + 7)
        font.setBold(True)
        self._value_label.setFont(font)

        layout.addWidget(self._title_label)
        layout.addWidget(self._value_label)

    def set_value(self, value: str) -> None:
        """Update the displayed value."""
        self._value_label.setText(value)

    def set_title(self, title: str) -> None:
        """Update the metric label."""
        self._title_label.setText(title)


class DashboardChart(QWidget):
    """Small dependency-free chart drawn with QPainter."""

    def __init__(self, kind: str = "horizontal_bar", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.kind = kind
        self.points: tuple[DashboardChartPoint, ...] = ()
        self.setMinimumHeight(150)

    def set_points(self, points: Iterable[DashboardChartPoint]) -> None:
        """Replace chart points and repaint."""
        self.points = tuple(points)
        self.update()

    def paintEvent(self, _event: object) -> None:  # type: ignore[override]
        """Paint either a line chart or a compact categorical bar chart."""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect().adjusted(10, 10, -10, -8)
        painter.fillRect(rect, QColor(17, 24, 39, 0))
        palette = current_palette()
        if not self.points:
            painter.setPen(QColor(palette.text_muted))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, tr("dashboard.no_data"))
            return

        if self.kind == "line":
            self._paint_line_chart(painter, rect)
        else:
            self._paint_horizontal_bars(painter, rect)

    def _paint_line_chart(self, painter: QPainter, rect: QRectF) -> None:
        """Paint trend data as a line with point markers."""
        plot = rect.adjusted(8, 10, -8, -28)
        max_value = max(point.value for point in self.points) or 1
        palette = current_palette()
        painter.setPen(QPen(QColor(palette.border), 1))
        for fraction in (0.0, 0.5, 1.0):
            y = plot.bottom() - plot.height() * fraction
            painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))

        if len(self.points) == 1:
            point = self.points[0]
            x = plot.center().x()
            y = plot.bottom() - (plot.height() * point.value / max_value)
            self._paint_marker(painter, QPointF(x, y), point.value)
            self._paint_axis_label(painter, x, plot.bottom() + 6, point.label)
            return

        coords: list[QPointF] = []
        step = plot.width() / max(1, len(self.points) - 1)
        for index, point in enumerate(self.points):
            x = plot.left() + step * index
            y = plot.bottom() - (plot.height() * point.value / max_value)
            coords.append(QPointF(x, y))

        area = QPainterPath(QPointF(coords[0].x(), plot.bottom()))
        for coord in coords:
            area.lineTo(coord)
        area.lineTo(QPointF(coords[-1].x(), plot.bottom()))
        area.closeSubpath()
        area_color = QColor(palette.info)
        area_color.setAlpha(35)
        painter.fillPath(area, area_color)

        line = QPainterPath(coords[0])
        for coord in coords[1:]:
            line.lineTo(coord)
        painter.setPen(QPen(QColor(palette.info), 2.4))
        painter.drawPath(line)

        label_step = max(1, len(coords) // 4)
        for index, (coord, point) in enumerate(zip(coords, self.points, strict=True)):
            self._paint_marker(painter, coord, point.value if len(coords) <= 6 else None)
            if index == 0 or index == len(coords) - 1 or index % label_step == 0:
                self._paint_axis_label(painter, coord.x(), plot.bottom() + 6, point.label)

    def _paint_marker(
        self, painter: QPainter, coord: QPointF, value: int | None
    ) -> None:
        palette = current_palette()
        painter.setPen(QPen(QColor(palette.bg), 2))
        painter.setBrush(QColor(palette.success))
        painter.drawEllipse(coord, 4.5, 4.5)
        if value is not None:
            painter.setPen(QColor(palette.text))
            painter.drawText(
                QRectF(coord.x() - 24, coord.y() - 24, 48, 16),
                Qt.AlignmentFlag.AlignCenter,
                str(value),
            )

    def _paint_axis_label(self, painter: QPainter, x: float, y: float, label: str) -> None:
        painter.setPen(QColor(current_palette().text_muted))
        painter.drawText(
            QRectF(x - 42, y, 84, 18),
            Qt.AlignmentFlag.AlignCenter,
            _short_label(label),
        )

    def _paint_horizontal_bars(self, painter: QPainter, rect: QRectF) -> None:
        """Paint categorical data as compact horizontal bars."""
        max_value = max(point.value for point in self.points) or 1
        palette = current_palette()
        visible_points = self.points[: max(1, int(rect.height() // 28))]
        row_height = min(24, max(18, int((rect.height() - 4) / len(visible_points))))
        label_width = min(118, max(72, int(rect.width() * 0.28)))
        value_width = 38
        bar_left = rect.left() + label_width + 10
        bar_max_width = max(24, rect.width() - label_width - value_width - 18)
        for index, point in enumerate(visible_points):
            y = rect.top() + index * row_height + 3
            label_rect = QRectF(rect.left(), y - 2, label_width, row_height)
            painter.setPen(QColor(palette.text))
            painter.drawText(
                label_rect,
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                _short_label(point.label),
            )
            track = QRectF(bar_left, y + 4, bar_max_width, 10)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(palette.surface_alt))
            painter.drawRoundedRect(track, 5, 5)
            width = max(4, bar_max_width * point.value / max_value)
            bar = QRectF(track.left(), track.top(), width, track.height())
            color = QColor(palette.info) if index % 2 == 0 else QColor(palette.success)
            painter.setBrush(color)
            painter.drawRoundedRect(bar, 5, 5)
            painter.setPen(QColor(palette.text))
            painter.drawText(
                QRectF(track.right() + 8, y - 2, value_width, row_height),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                str(point.value),
            )


class DashboardPage(BasePage):
    """Overview page with detailed pipeline metrics, filters, charts, and tables."""

    status_message = Signal(str)
    article_view_requested = Signal(int)
    article_recrawl_requested = Signal(int)
    article_delete_requested = Signal(int)
    video_rerender_requested = Signal(int)
    video_delete_requested = Signal(int)

    def __init__(
        self,
        service: DashboardService | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._workers: list[Any] = []
        self._last_snapshot: DashboardSnapshot | None = None

        self._article_page = 1
        self._video_page = 1
        self._page_size = 10

        self._body = QWidget(self)
        body_layout = QVBoxLayout(self._body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(12)
        self.content_layout.insertWidget(0, self._body, 1)

        self._scroll = QScrollArea(self._body)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        body_layout.addWidget(self._scroll, 1)

        self._content = QWidget()
        self._scroll.setWidget(self._content)
        self._main_layout = QVBoxLayout(self._content)
        self._main_layout.setContentsMargins(0, 0, 0, 0)
        self._main_layout.setSpacing(12)

        self._build_header()
        self._build_filters()
        self._build_metric_grid()
        self._build_charts()
        self._build_tables()

        self._set_actions_enabled(self._service is not None)
        self._on_range_changed()

    # --- Build ---------------------------------------------------------------

    def _build_header(self) -> None:
        header = QHBoxLayout()
        self._heading = QLabel(tr("dashboard.title"))
        heading_font = self._heading.font()
        heading_font.setPointSize(heading_font.pointSize() + 5)
        heading_font.setBold(True)
        self._heading.setFont(heading_font)
        header.addWidget(self._heading)
        header.addStretch(1)
        self._status_label = QLabel(tr("dashboard.not_connected"))
        self._status_label.setObjectName("Muted")
        header.addWidget(self._status_label)
        self.refresh_button = QPushButton(tr("common.refresh"))
        self.refresh_button.setObjectName("Primary")
        self.refresh_button.clicked.connect(self.refresh)
        header.addWidget(self.refresh_button)
        self._main_layout.addLayout(header)

    def _build_filters(self) -> None:
        panel = QFrame(self._content)
        panel.setObjectName("Surface")
        row = QHBoxLayout(panel)
        row.setContentsMargins(14, 12, 14, 12)
        row.setSpacing(8)

        self.range_label = QLabel(tr("dashboard.range"))
        self.range_label.setObjectName("Muted")
        self.range_combo = QComboBox()
        self._set_range_items()
        self.range_combo.currentIndexChanged.connect(self._on_range_changed)

        self.start_date_edit = QDateEdit(QDate.currentDate())
        self.start_date_edit.setCalendarPopup(True)
        self.end_date_edit = QDateEdit(QDate.currentDate())
        self.end_date_edit.setCalendarPopup(True)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(tr("dashboard.search_placeholder"))
        self.article_status_combo = QComboBox()
        self.video_status_combo = QComboBox()
        self._set_status_items()
        self.apply_filter_button = QPushButton(tr("dashboard.apply_filters"))
        self.apply_filter_button.clicked.connect(self._apply_filters)
        self.reset_filter_button = QPushButton(tr("dashboard.reset_filters"))
        self.reset_filter_button.clicked.connect(self._reset_filters)

        for widget in (
            self.range_label,
            self.range_combo,
            self.start_date_edit,
            self.end_date_edit,
            self.search_edit,
            self.article_status_combo,
            self.video_status_combo,
            self.apply_filter_button,
            self.reset_filter_button,
        ):
            row.addWidget(widget)
        self._main_layout.addWidget(panel)

    def _build_metric_grid(self) -> None:
        self._metric_title_keys = {
            "articles_total": "dashboard.articles_total",
            "articles_new": "dashboard.articles_new",
            "articles_extracted": "dashboard.articles_extracted",
            "articles_failed": "dashboard.articles_failed",
            "articles_pending": "dashboard.articles_pending",
            "articles_approved": "dashboard.approved_for_render",
            "videos_total": "dashboard.videos_total",
            "videos_pending": "dashboard.videos_pending",
            "videos_failed": "dashboard.videos_failed",
            "videos_done": "dashboard.videos_done",
            "tiktok_uploads": "dashboard.tiktok_uploads",
            "tiktok_attempts": "dashboard.tiktok_attempts",
            "tiktok_failed": "dashboard.tiktok_failed",
            "completion_rate": "dashboard.completion_rate",
            "avg_processing": "dashboard.avg_processing",
            "last_crawl": "dashboard.last_crawl",
            "last_render": "dashboard.last_render",
            "last_tiktok": "dashboard.last_tiktok",
        }
        metric_grid = QGridLayout()
        metric_grid.setContentsMargins(0, 0, 0, 0)
        metric_grid.setSpacing(12)
        self._metric_cards: dict[str, StatCard] = {}
        for index, (key, title_key) in enumerate(self._metric_title_keys.items()):
            card = StatCard(tr(title_key))
            self._metric_cards[key] = card
            metric_grid.addWidget(card, index // 4, index % 4)
            metric_grid.setColumnStretch(index % 4, 1)
        self._cards = dict(self._metric_cards)
        self._cards["articles"] = self._metric_cards["articles_total"]
        self._cards["approved"] = self._metric_cards["articles_approved"]
        self._cards["videos"] = self._metric_cards["videos_done"]
        self._main_layout.addLayout(metric_grid)

    def _build_charts(self) -> None:
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(12)
        self._article_trend_chart = DashboardChart("line")
        self._video_trend_chart = DashboardChart("line")
        self._article_status_chart = DashboardChart("horizontal_bar")
        self._video_status_chart = DashboardChart("horizontal_bar")
        self._top_sources_chart = DashboardChart("horizontal_bar")
        self._error_chart = DashboardChart("horizontal_bar")
        chart_specs = [
            ("dashboard.chart_articles_by_day", self._article_trend_chart),
            ("dashboard.chart_videos_by_day", self._video_trend_chart),
            ("dashboard.chart_article_status", self._article_status_chart),
            ("dashboard.chart_video_status", self._video_status_chart),
            ("dashboard.chart_top_sources", self._top_sources_chart),
            ("dashboard.chart_errors", self._error_chart),
        ]
        self._chart_titles: list[tuple[QLabel, str]] = []
        for index, (title_key, chart) in enumerate(chart_specs):
            panel, title = self._chart_panel(tr(title_key), chart)
            self._chart_titles.append((title, title_key))
            grid.addWidget(panel, index // 3, index % 3)
            grid.setColumnStretch(index % 3, 1)
        self._main_layout.addLayout(grid)

    def _chart_panel(self, title: str, chart: DashboardChart) -> tuple[QFrame, QLabel]:
        panel = QFrame(self._content)
        panel.setObjectName("Surface")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        title_label = QLabel(title)
        title_label.setObjectName("Muted")
        layout.addWidget(title_label)
        layout.addWidget(chart, 1)
        return panel, title_label

    def _build_tables(self) -> None:
        self._recent_article_header_keys = [
            "dashboard.col_id",
            "dashboard.col_title",
            "dashboard.col_status",
            "dashboard.col_source",
            "dashboard.col_images",
            "dashboard.col_viral",
            "dashboard.col_created",
            "dashboard.col_keywords",
        ]
        self._recent_video_header_keys = [
            "dashboard.col_id",
            "dashboard.col_title",
            "dashboard.col_status",
            "dashboard.col_progress",
            "dashboard.col_duration",
            "dashboard.col_created",
            "dashboard.col_output",
        ]
        self._tiktok_channel_header_keys = [
            "dashboard.col_channel",
            "dashboard.col_username",
            "dashboard.col_tiktok_posted",
            "dashboard.col_tiktok_failed",
            "dashboard.col_tiktok_total",
            "dashboard.col_last_upload",
        ]
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(12)
        articles_panel = self._build_article_table_panel()
        videos_panel = self._build_video_table_panel()
        grid.addWidget(articles_panel, 0, 0)
        grid.addWidget(videos_panel, 0, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        self._main_layout.addLayout(grid)

        self._main_layout.addWidget(self._build_tiktok_details_panel())

        details_grid = QGridLayout()
        details_grid.setContentsMargins(0, 0, 0, 0)
        details_grid.setSpacing(12)
        article_panel, self._article_breakdown_title, self._article_breakdown_value = (
            self._build_text_panel(tr("dashboard.article_breakdown"))
        )
        video_panel, self._video_breakdown_title, self._video_breakdown_value = (
            self._build_text_panel(tr("dashboard.video_breakdown"))
        )
        next_panel, self._next_action_title, self._next_action_value = self._build_text_panel(
            tr("dashboard.next_action")
        )
        details_grid.addWidget(article_panel, 0, 0)
        details_grid.addWidget(video_panel, 0, 1)
        details_grid.addWidget(next_panel, 0, 2)
        for col in range(3):
            details_grid.setColumnStretch(col, 1)
        self._main_layout.addLayout(details_grid)
        self._main_layout.addStretch(1)

    def _build_tiktok_details_panel(self) -> QFrame:
        """Build the toggleable TikTok per-channel detail table."""
        panel = QFrame(self._content)
        panel.setObjectName("Surface")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        header = QHBoxLayout()
        self._tiktok_channels_title = QLabel(tr("dashboard.tiktok_channels"))
        self._tiktok_channels_title.setObjectName("Muted")
        header.addWidget(self._tiktok_channels_title)
        header.addStretch(1)
        self._toggle_tiktok_details_button = QPushButton(
            tr("dashboard.hide_tiktok_details")
        )
        self._toggle_tiktok_details_button.setObjectName("Ghost")
        self._toggle_tiktok_details_button.clicked.connect(self._toggle_tiktok_details)
        header.addWidget(self._toggle_tiktok_details_button)
        layout.addLayout(header)

        self._tiktok_channels_table = QTableWidget(
            0, len(self._tiktok_channel_header_keys), panel
        )
        self._tiktok_details_panel = self._tiktok_channels_table
        self._tiktok_channels_table.setHorizontalHeaderLabels(
            [tr(key) for key in self._tiktok_channel_header_keys]
        )
        self._tiktok_channels_table.setAlternatingRowColors(True)
        self._tiktok_channels_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self._tiktok_channels_table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self._tiktok_channels_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self._tiktok_channels_table.verticalHeader().setVisible(False)
        self._tiktok_channels_table.horizontalHeader().setStretchLastSection(True)
        self._tiktok_channels_table.setMinimumHeight(160)
        layout.addWidget(self._tiktok_channels_table, 1)
        return panel

    def _build_article_table_panel(self) -> QFrame:
        panel, self._recent_articles_title, self._recent_articles_table = self._build_table_panel(
            tr("dashboard.recent_articles"),
            [tr(key) for key in self._recent_article_header_keys],
        )
        self._article_action_buttons = self._add_action_row(
            panel.layout(),
            {
                "view": (tr("dashboard.action_view"), self._view_selected_article),
                "recrawl": (tr("dashboard.action_recrawl"), self._recrawl_selected_article),
                "delete": (tr("dashboard.action_delete"), self._delete_selected_article),
            },
        )
        self._article_prev_button, self._article_page_label, self._article_next_button = (
            self._add_pager(panel.layout(), self._prev_article_page, self._next_article_page)
        )
        return panel

    def _build_video_table_panel(self) -> QFrame:
        panel, self._recent_videos_title, self._recent_videos_table = self._build_table_panel(
            tr("dashboard.recent_videos"),
            [tr(key) for key in self._recent_video_header_keys],
        )
        self._video_action_buttons = self._add_action_row(
            panel.layout(),
            {
                "open": (tr("dashboard.action_open_output"), self._open_selected_video),
                "rerender": (tr("dashboard.action_rerender"), self._rerender_selected_video),
                "delete": (tr("dashboard.action_delete"), self._delete_selected_video),
            },
        )
        self._video_prev_button, self._video_page_label, self._video_next_button = (
            self._add_pager(panel.layout(), self._prev_video_page, self._next_video_page)
        )
        return panel

    def _build_table_panel(
        self, title: str, headers: list[str]
    ) -> tuple[QFrame, QLabel, QTableWidget]:
        panel = QFrame(self._content)
        panel.setObjectName("Surface")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        title_label = QLabel(title)
        title_label.setObjectName("Muted")
        table = QTableWidget(0, len(headers), panel)
        table.setHorizontalHeaderLabels(headers)
        table.setAlternatingRowColors(True)
        table.setSortingEnabled(True)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.verticalHeader().setVisible(False)
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(True)
        table.setMinimumHeight(240)
        layout.addWidget(title_label)
        layout.addWidget(table, 1)
        return panel, title_label, table

    def _build_text_panel(self, title: str) -> tuple[QFrame, QLabel, QLabel]:
        panel = QFrame(self._content)
        panel.setObjectName("Surface")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        title_label = QLabel(title)
        title_label.setObjectName("Muted")
        value_label = QLabel(tr("dashboard.no_data"))
        value_label.setWordWrap(True)
        value_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(title_label)
        layout.addWidget(value_label)
        layout.addStretch(1)
        return panel, title_label, value_label

    def _add_action_row(
        self, layout: object, actions: dict[str, tuple[str, Callable[[], None]]]
    ) -> dict[str, QPushButton]:
        row = QHBoxLayout()
        buttons: dict[str, QPushButton] = {}
        for key, (label, callback) in actions.items():
            button = QPushButton(label)
            button.clicked.connect(callback)
            button.setEnabled(False)
            row.addWidget(button)
            buttons[key] = button
        row.addStretch(1)
        layout.addItem(row)  # type: ignore[attr-defined]
        return buttons

    def _add_pager(
        self, layout: object, prev_cb: Callable[[], None], next_cb: Callable[[], None]
    ) -> tuple[QPushButton, QLabel, QPushButton]:
        row = QHBoxLayout()
        prev_button = QPushButton(tr("dashboard.prev_page"))
        next_button = QPushButton(tr("dashboard.next_page"))
        label = QLabel("Page 1 / 1")
        label.setObjectName("Muted")
        prev_button.clicked.connect(prev_cb)
        next_button.clicked.connect(next_cb)
        row.addStretch(1)
        row.addWidget(prev_button)
        row.addWidget(label)
        row.addWidget(next_button)
        layout.addItem(row)  # type: ignore[attr-defined]
        return prev_button, label, next_button

    # --- Data flow -----------------------------------------------------------

    def _set_actions_enabled(self, enabled: bool) -> None:
        self.refresh_button.setEnabled(enabled)
        self.apply_filter_button.setEnabled(enabled)
        self.reset_filter_button.setEnabled(enabled)

    def set_service(self, service: DashboardService) -> None:
        """Attach a Dashboard service after construction."""
        self._service = service
        self._status_label.setText(tr("dashboard.ready"))
        self._set_actions_enabled(True)
        if self.is_loaded:
            self.refresh()

    def set_metric(self, key: str, value: str) -> None:
        """Update one of the summary cards. Unknown keys are ignored."""
        card = self._cards.get(key)
        if card is not None:
            logger.info("Dashboard: metric '%s' updated to %s.", key, value)
            card.set_value(value)

    def refresh(self) -> None:
        """Reload Dashboard metrics from the attached service."""
        if self._service is None:
            self._status_label.setText(tr("dashboard.not_connected"))
            return
        filters = self._current_filters()
        self._set_actions_enabled(False)
        self._status_label.setText(tr("common.loading"))
        worker = self._spawn(lambda: self._service.snapshot(filters))
        worker.finished_ok.connect(self._apply_snapshot)
        worker.error.connect(self._on_refresh_error)
        worker.finished.connect(lambda: self._set_actions_enabled(self._service is not None))
        worker.start()

    def _apply_snapshot(self, snapshot: object) -> None:
        """Apply a Dashboard snapshot to cards, charts, and tables."""
        if not isinstance(snapshot, DashboardSnapshot):
            return
        self._last_snapshot = snapshot
        self._article_page = snapshot.article_page
        self._video_page = snapshot.video_page
        self._page_size = snapshot.page_size

        self.set_metric("articles_total", f"{snapshot.articles_total:,}")
        self.set_metric("articles_new", f"{snapshot.articles_new:,}")
        self.set_metric("articles_extracted", f"{snapshot.articles_extracted:,}")
        self.set_metric("articles_failed", f"{snapshot.articles_failed:,}")
        self.set_metric("articles_pending", f"{snapshot.articles_pending:,}")
        self.set_metric("articles_approved", f"{snapshot.articles_approved:,}")
        self.set_metric("videos_total", f"{snapshot.videos_total:,}")
        self.set_metric("videos_pending", f"{snapshot.videos_pending:,}")
        self.set_metric("videos_failed", f"{snapshot.videos_failed:,}")
        videos_done = snapshot.videos_done or snapshot.videos_rendered
        self.set_metric("videos_done", f"{videos_done:,}")
        self.set_metric("tiktok_uploads", f"{snapshot.tiktok_uploads:,}")
        self.set_metric("tiktok_attempts", f"{snapshot.tiktok_attempts:,}")
        self.set_metric("tiktok_failed", f"{snapshot.tiktok_failed:,}")
        self.set_metric("completion_rate", _format_percent(snapshot.completion_rate))
        self.set_metric("avg_processing", _format_timespan(snapshot.avg_processing_seconds))
        self.set_metric("last_crawl", _format_datetime(snapshot.last_crawl_at))
        self.set_metric("last_render", _format_datetime(snapshot.last_render_at))
        self.set_metric("last_tiktok", _format_datetime(snapshot.last_tiktok_upload_at))

        self._article_breakdown_value.setText(
            _format_breakdown(snapshot.article_status_counts, ArticleStatus)
        )
        self._video_breakdown_value.setText(_format_video_breakdown(snapshot))
        self._next_action_value.setText(_pipeline_summary(snapshot))
        self._article_trend_chart.set_points(snapshot.article_trend)
        self._video_trend_chart.set_points(snapshot.video_trend)
        self._article_status_chart.set_points(
            _status_points(snapshot.article_status_counts, ArticleStatus)
        )
        self._video_status_chart.set_points(
            _status_points(snapshot.video_status_counts, RenderStatus)
        )
        self._top_sources_chart.set_points(snapshot.top_sources)
        self._error_chart.set_points(snapshot.error_breakdown)

        _populate_article_table(self._recent_articles_table, snapshot)
        _populate_video_table(self._recent_videos_table, snapshot)
        _populate_tiktok_channels_table(self._tiktok_channels_table, snapshot)
        self._update_pagers(snapshot)
        self._update_action_buttons()
        self._status_label.setText(tr("dashboard.refreshed"))
        self.status_message.emit(tr("dashboard.refreshed"))

    def _toggle_tiktok_details(self) -> None:
        """Hide or show the TikTok channel detail table."""
        visible = self._tiktok_details_panel.isHidden()
        self._tiktok_details_panel.setVisible(visible)
        self._toggle_tiktok_details_button.setText(
            tr("dashboard.hide_tiktok_details")
            if visible
            else tr("dashboard.show_tiktok_details")
        )

    def _on_refresh_error(self, message: str) -> None:
        text = tr("common.error", message=message)
        self._status_label.setText(text)
        self.status_message.emit(text)

    def on_first_show(self) -> None:
        logger.info("Dashboard opened.")
        self.content_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.refresh()

    def _spawn(self, coro_factory: Callable[[], Any]) -> Any:
        from app_newsflow_legacy.workers.base_worker import CallableWorker

        worker = CallableWorker(coro_factory)
        self._track(worker)
        return worker

    def _track(self, worker: Any) -> None:
        self._workers.append(worker)
        worker.finished.connect(
            lambda: self._workers.remove(worker) if worker in self._workers else None
        )

    # --- Filters / paging ----------------------------------------------------

    def _current_filters(self) -> DashboardFilters:
        period = str(self.range_combo.currentData() or "all")
        start, end = self._date_range(period)
        return DashboardFilters(
            period=period,
            start=start,
            end=end,
            search=self.search_edit.text().strip(),
            article_status=self.article_status_combo.currentData(),
            video_status=self.video_status_combo.currentData(),
            article_page=max(self._article_page, 1),
            video_page=max(self._video_page, 1),
            page_size=self._page_size,
        )

    def _date_range(self, period: str) -> tuple[datetime | None, datetime | None]:
        today = QDate.currentDate().toPython()
        if period == "today":
            return _day_bounds(today)
        if period == "week":
            start = today - timedelta(days=today.weekday())
            return datetime.combine(start, time.min), datetime.combine(today, time.max)
        if period == "month":
            start = today.replace(day=1)
            return datetime.combine(start, time.min), datetime.combine(today, time.max)
        if period == "custom":
            start = self.start_date_edit.date().toPython()
            end = self.end_date_edit.date().toPython()
            return datetime.combine(start, time.min), datetime.combine(end, time.max)
        return None, None

    def _on_range_changed(self) -> None:
        custom = self.range_combo.currentData() == "custom"
        self.start_date_edit.setEnabled(custom)
        self.end_date_edit.setEnabled(custom)

    def _apply_filters(self) -> None:
        self._article_page = 1
        self._video_page = 1
        self.refresh()

    def _reset_filters(self) -> None:
        self.range_combo.setCurrentIndex(self.range_combo.findData("all"))
        self.search_edit.clear()
        self.article_status_combo.setCurrentIndex(0)
        self.video_status_combo.setCurrentIndex(0)
        self._article_page = 1
        self._video_page = 1
        self.refresh()

    def _prev_article_page(self) -> None:
        if self._article_page > 1:
            self._article_page -= 1
            self.refresh()

    def _next_article_page(self) -> None:
        self._article_page += 1
        self.refresh()

    def _prev_video_page(self) -> None:
        if self._video_page > 1:
            self._video_page -= 1
            self.refresh()

    def _next_video_page(self) -> None:
        self._video_page += 1
        self.refresh()

    def _update_pagers(self, snapshot: DashboardSnapshot) -> None:
        article_pages = max(1, ceil(snapshot.article_total_filtered / snapshot.page_size))
        video_pages = max(1, ceil(snapshot.video_total_filtered / snapshot.page_size))
        self._article_page_label.setText(f"Page {snapshot.article_page} / {article_pages}")
        self._video_page_label.setText(f"Page {snapshot.video_page} / {video_pages}")
        self._article_prev_button.setEnabled(snapshot.article_page > 1)
        self._article_next_button.setEnabled(snapshot.article_page < article_pages)
        self._video_prev_button.setEnabled(snapshot.video_page > 1)
        self._video_next_button.setEnabled(snapshot.video_page < video_pages)

    # --- Actions -------------------------------------------------------------

    def _selected_article_id(self) -> int | None:
        return _selected_row_id(self._recent_articles_table)

    def _selected_video_id(self) -> int | None:
        return _selected_row_id(self._recent_videos_table)

    def _view_selected_article(self) -> None:
        article_id = self._selected_article_id()
        if article_id is not None:
            self.article_view_requested.emit(article_id)

    def _recrawl_selected_article(self) -> None:
        article_id = self._selected_article_id()
        if article_id is not None:
            self.article_recrawl_requested.emit(article_id)

    def _delete_selected_article(self) -> None:
        article_id = self._selected_article_id()
        if article_id is not None:
            self.article_delete_requested.emit(article_id)

    def _open_selected_video(self) -> None:
        row = self._recent_videos_table.currentRow()
        item = self._recent_videos_table.item(row, 6) if row >= 0 else None
        path = item.text() if item is not None else ""
        if path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _rerender_selected_video(self) -> None:
        video_id = self._selected_video_id()
        if video_id is not None:
            self.video_rerender_requested.emit(video_id)

    def _delete_selected_video(self) -> None:
        video_id = self._selected_video_id()
        if video_id is not None:
            self.video_delete_requested.emit(video_id)

    def _update_action_buttons(self) -> None:
        article_enabled = self._recent_articles_table.rowCount() > 0
        video_enabled = self._recent_videos_table.rowCount() > 0
        if article_enabled and self._recent_articles_table.currentRow() < 0:
            self._recent_articles_table.selectRow(0)
        if video_enabled and self._recent_videos_table.currentRow() < 0:
            self._recent_videos_table.selectRow(0)
        for button in self._article_action_buttons.values():
            button.setEnabled(article_enabled)
        for button in self._video_action_buttons.values():
            button.setEnabled(video_enabled)

    # --- i18n ----------------------------------------------------------------

    def retranslate_ui(self) -> None:
        """Re-render Dashboard labels in the active language."""
        self._heading.setText(tr("dashboard.title"))
        self.refresh_button.setText(tr("common.refresh"))
        self.range_label.setText(tr("dashboard.range"))
        self.search_edit.setPlaceholderText(tr("dashboard.search_placeholder"))
        self.apply_filter_button.setText(tr("dashboard.apply_filters"))
        self.reset_filter_button.setText(tr("dashboard.reset_filters"))
        self._set_range_items()
        self._set_status_items()
        for key, title_key in self._metric_title_keys.items():
            self._metric_cards[key].set_title(tr(title_key))
        for title, key in self._chart_titles:
            title.setText(tr(key))
        self._article_breakdown_title.setText(tr("dashboard.article_breakdown"))
        self._video_breakdown_title.setText(tr("dashboard.video_breakdown"))
        self._next_action_title.setText(tr("dashboard.next_action"))
        self._recent_articles_title.setText(tr("dashboard.recent_articles"))
        self._recent_videos_title.setText(tr("dashboard.recent_videos"))
        self._tiktok_channels_title.setText(tr("dashboard.tiktok_channels"))
        self._toggle_tiktok_details_button.setText(
            tr("dashboard.hide_tiktok_details")
            if not self._tiktok_details_panel.isHidden()
            else tr("dashboard.show_tiktok_details")
        )
        self._recent_articles_table.setHorizontalHeaderLabels(
            [tr(key) for key in self._recent_article_header_keys]
        )
        self._recent_videos_table.setHorizontalHeaderLabels(
            [tr(key) for key in self._recent_video_header_keys]
        )
        self._tiktok_channels_table.setHorizontalHeaderLabels(
            [tr(key) for key in self._tiktok_channel_header_keys]
        )
        self._article_action_buttons["view"].setText(tr("dashboard.action_view"))
        self._article_action_buttons["recrawl"].setText(tr("dashboard.action_recrawl"))
        self._article_action_buttons["delete"].setText(tr("dashboard.action_delete"))
        self._video_action_buttons["open"].setText(tr("dashboard.action_open_output"))
        self._video_action_buttons["rerender"].setText(tr("dashboard.action_rerender"))
        self._video_action_buttons["delete"].setText(tr("dashboard.action_delete"))
        self._article_prev_button.setText(tr("dashboard.prev_page"))
        self._article_next_button.setText(tr("dashboard.next_page"))
        self._video_prev_button.setText(tr("dashboard.prev_page"))
        self._video_next_button.setText(tr("dashboard.next_page"))
        if self._last_snapshot is not None:
            self._apply_snapshot(self._last_snapshot)

    def _set_range_items(self) -> None:
        current = self.range_combo.currentData() if hasattr(self, "range_combo") else "all"
        self.range_combo.blockSignals(True)
        self.range_combo.clear()
        for label, value in (
            (tr("dashboard.range_today"), "today"),
            (tr("dashboard.range_week"), "week"),
            (tr("dashboard.range_month"), "month"),
            (tr("dashboard.range_all"), "all"),
            (tr("dashboard.range_custom"), "custom"),
        ):
            self.range_combo.addItem(label, value)
        index = self.range_combo.findData(current or "all")
        self.range_combo.setCurrentIndex(
            index if index >= 0 else self.range_combo.findData("all")
        )
        self.range_combo.blockSignals(False)

    def _set_status_items(self) -> None:
        article_value = (
            self.article_status_combo.currentData()
            if hasattr(self, "article_status_combo")
            else None
        )
        video_value = (
            self.video_status_combo.currentData()
            if hasattr(self, "video_status_combo")
            else None
        )
        self.article_status_combo.blockSignals(True)
        self.video_status_combo.blockSignals(True)
        self.article_status_combo.clear()
        self.video_status_combo.clear()
        self.article_status_combo.addItem(tr("dashboard.all_article_statuses"), None)
        for status in ArticleStatus:
            self.article_status_combo.addItem(
                _status_label(status, status.value), status.value
            )
        self.video_status_combo.addItem(tr("dashboard.all_video_statuses"), None)
        for status in RenderStatus:
            self.video_status_combo.addItem(
                _status_label(status, status.value), status.value
            )
        self.article_status_combo.setCurrentIndex(
            max(0, self.article_status_combo.findData(article_value))
        )
        self.video_status_combo.setCurrentIndex(
            max(0, self.video_status_combo.findData(video_value))
        )
        self.article_status_combo.blockSignals(False)
        self.video_status_combo.blockSignals(False)


def _day_bounds(value: object) -> tuple[datetime, datetime]:
    return datetime.combine(value, time.min), datetime.combine(value, time.max)


def _format_breakdown(counts: dict[str, int], enum_type: type[Enum]) -> str:
    rows: list[str] = []
    seen: set[str] = set()
    for member in enum_type:
        key = str(getattr(member, "value", member))
        total = int(counts.get(key, 0))
        if total <= 0:
            continue
        rows.append(f"{_status_label(member, key)}: {total:,}")
        seen.add(key)
    for key in sorted(
        k for k, v in counts.items() if k not in seen and int(v) > 0
    ):
        rows.append(f"{_status_label(None, key)}: {int(counts[key]):,}")
    return "\n".join(rows) if rows else tr("dashboard.no_data")


def _status_points(
    counts: dict[str, int], enum_type: type[Enum]
) -> tuple[DashboardChartPoint, ...]:
    points: list[DashboardChartPoint] = []
    for member in enum_type:
        key = str(getattr(member, "value", member))
        value = int(counts.get(key, 0))
        if value > 0:
            points.append(DashboardChartPoint(_status_label(member, key), value))
    return tuple(points)


def _status_label(member: Enum | None, fallback: str) -> str:
    if isinstance(member, RenderStatus):
        return member.label
    return fallback.replace("_", " ").title().replace("  ", " ")


def _format_video_breakdown(snapshot: DashboardSnapshot) -> str:
    rows = [
        tr("dashboard.total_videos", count=f"{snapshot.videos_total:,}"),
        tr("dashboard.pending_videos", count=f"{snapshot.videos_pending:,}"),
        tr("dashboard.failed_videos", count=f"{snapshot.videos_failed:,}"),
    ]
    status_rows = _format_breakdown(snapshot.video_status_counts, RenderStatus)
    if status_rows != tr("dashboard.no_data"):
        rows.append(status_rows)
    return "\n".join(rows)


def _pipeline_summary(snapshot: DashboardSnapshot) -> str:
    rows = [
        _next_action(snapshot),
        tr("dashboard.ready_articles", count=f"{snapshot.articles_approved:,}"),
        tr("dashboard.pending_videos", count=f"{snapshot.videos_pending:,}"),
        tr("dashboard.failed_videos", count=f"{snapshot.videos_failed:,}"),
        tr("dashboard.completion_line", rate=_format_percent(snapshot.completion_rate)),
    ]
    rows.extend(_growth_loop_lines(snapshot))
    return "\n".join(rows)


def _growth_loop_lines(snapshot: DashboardSnapshot) -> list[str]:
    """Return compact Content Intelligence lines for the Dashboard summary."""
    rows: list[str] = []
    if snapshot.top_opportunities:
        article = snapshot.top_opportunities[0]
        score = (
            article.opportunity_score
            if article.opportunity_score is not None
            else article.viral_score
        )
        rows.append(
            tr(
                "dashboard.top_opportunity_line",
                title=article.title,
                score=_format_score(score),
            )
        )
    if snapshot.rejected_articles:
        rows.append(
            tr("dashboard.rejected_line", count=f"{len(snapshot.rejected_articles):,}")
        )
    if snapshot.best_content_sources:
        rows.append(
            tr(
                "dashboard.best_source_line",
                signal=_format_signal(snapshot.best_content_sources[0]),
            )
        )
    if snapshot.weak_content_sources:
        rows.append(
            tr(
                "dashboard.weak_source_line",
                signal=_format_signal(snapshot.weak_content_sources[0]),
            )
        )
    if snapshot.best_angle_patterns:
        rows.append(
            tr(
                "dashboard.best_angle_line",
                signal=_format_signal(snapshot.best_angle_patterns[0]),
            )
        )
    if snapshot.best_posting_windows:
        rows.append(
            tr(
                "dashboard.best_window_line",
                signal=_format_signal(snapshot.best_posting_windows[0]),
            )
        )
    return rows


def _next_action(snapshot: DashboardSnapshot) -> str:
    if snapshot.articles_total <= 0:
        return tr("dashboard.next_crawl")
    if snapshot.articles_approved > 0 and snapshot.videos_rendered <= 0:
        return tr("dashboard.next_create_video")
    if snapshot.videos_rendered > snapshot.tiktok_uploads:
        return tr("dashboard.next_publish")
    return tr("dashboard.next_review")


def _populate_article_table(table: QTableWidget, snapshot: DashboardSnapshot) -> None:
    table.setSortingEnabled(False)
    rows = list(snapshot.recent_articles)
    table.setRowCount(len(rows))
    for row_index, article in enumerate(rows):
        values = [
            str(article.id),
            article.title,
            _status_value(article.status, ArticleStatus),
            article.source_name,
            f"{article.image_count:,}",
            _format_score(
                article.opportunity_score
                if article.opportunity_score is not None
                else article.viral_score
            ),
            _format_datetime(article.created_at),
            ", ".join(article.keywords),
        ]
        for col, value in enumerate(values):
            _set_item(table, row_index, col, value, status=article.status if col == 2 else None)
    table.setSortingEnabled(True)
    table.resizeRowsToContents()


def _populate_video_table(table: QTableWidget, snapshot: DashboardSnapshot) -> None:
    table.setSortingEnabled(False)
    rows = list(snapshot.recent_videos)
    table.setRowCount(len(rows))
    for row_index, video in enumerate(rows):
        values = [
            str(video.id),
            video.title,
            _status_value(video.status, RenderStatus),
            f"{video.progress_percent}%",
            _format_duration(video.duration_sec),
            _format_datetime(video.created_at),
            video.file_path,
        ]
        for col, value in enumerate(values):
            _set_item(table, row_index, col, value, status=video.status if col == 2 else None)
    table.setSortingEnabled(True)
    table.resizeRowsToContents()


def _populate_tiktok_channels_table(
    table: QTableWidget, snapshot: DashboardSnapshot
) -> None:
    """Populate TikTok per-account upload counts."""
    table.setSortingEnabled(False)
    rows = list(snapshot.tiktok_channels)
    table.setRowCount(len(rows))
    for row_index, channel in enumerate(rows):
        values = [
            channel.display_name,
            channel.username,
            f"{channel.success_count:,}",
            f"{channel.failed_count:,}",
            f"{channel.total_count:,}",
            _format_datetime(channel.last_upload_at),
        ]
        for col, value in enumerate(values):
            _set_item(table, row_index, col, value)
    table.setSortingEnabled(False)
    table.resizeRowsToContents()

def _set_item(
    table: QTableWidget, row: int, column: int, text: str, *, status: str | None = None
) -> None:
    item = QTableWidgetItem(text)
    item.setToolTip(text)
    if status:
        bg, fg = _status_colors(status)
        item.setBackground(bg)
        item.setForeground(fg)
    table.setItem(row, column, item)


def _status_value(value: str, enum_type: type[Enum]) -> str:
    try:
        member = enum_type(value)
    except ValueError:
        return _status_label(None, value)
    return _status_label(member, value)


def _status_colors(status: str) -> tuple[QColor, QColor]:
    key = str(status).lower()
    if key in {
        RenderStatus.DONE.value,
        ArticleStatus.PUBLISHED.value,
        ArticleStatus.RENDERED.value,
    }:
        return QColor(34, 197, 94, 42), QColor("#86efac")
    if "fail" in key or "error" in key:
        return QColor(239, 68, 68, 42), QColor("#fca5a5")
    if key in {RenderStatus.PENDING.value, ArticleStatus.NEW.value}:
        return QColor(245, 158, 11, 42), QColor("#fcd34d")
    return QColor(56, 189, 248, 34), QColor("#bae6fd")


def _format_score(score: float | None) -> str:
    if score is None:
        return "-"
    return f"{score:.0f}"


def _format_duration(duration: float | None) -> str:
    if duration is None:
        return "-"
    return f"{duration:.0f}s"


def _format_timespan(seconds: float | None) -> str:
    if seconds is None:
        return tr("common.never")
    if seconds < 60:
        return f"{seconds:.0f}s"
    minutes = seconds / 60
    if minutes < 60:
        return f"{minutes:.0f}m"
    return f"{minutes / 60:.1f}h"


def _format_percent(value: float) -> str:
    if float(value).is_integer():
        return f"{int(value)}%"
    return f"{value:.1f}%"


def _format_signal(signal: object) -> str:
    label = str(getattr(signal, "label", "") or "-")
    value = float(getattr(signal, "value", 0.0) or 0.0)
    return f"{label} ({_format_percent(value)})"


def _format_datetime(value: object) -> str:
    formatter = getattr(value, "strftime", None)
    if callable(formatter):
        return str(formatter("%Y-%m-%d %H:%M"))
    return "-"


def _short_label(value: str) -> str:
    text = str(value)
    return text if len(text) <= 10 else f"{text[:9]}..."


def _selected_row_id(table: QTableWidget) -> int | None:
    row = table.currentRow()
    if row < 0 and table.rowCount() > 0:
        row = 0
    item = table.item(row, 0) if row >= 0 else None
    if item is None:
        return None
    try:
        return int(item.text())
    except ValueError:
        return None


__all__ = ["DashboardChart", "DashboardPage", "StatCard"]
