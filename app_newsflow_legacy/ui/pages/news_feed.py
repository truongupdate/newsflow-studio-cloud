"""News Feed page (3-panel article workspace).

File: app/ui/pages/news_feed.py
Purpose: Present crawled articles in a modern editorial workspace split
    into three panels: (1) a virtualized article table (QTableView backed by a
    :class:`~app.ui.pages.news_feed_model.NewsFeedTableModel`) with a filter bar
    and column sorting, (2) a structured detail panel with per-article actions,
    and (3) a full-article viewer. The operator can trigger a manual crawl, which
    runs on a background :class:`ManualCrawlWorker` (QThread) so the UI never
    freezes (Req 4.3), reflects per-article progress in real time (Req 4.7), and
    refreshes the feed when complete.

Design:
    The page owns no data access. It talks to a :class:`NewsFeedService` (read
    projections + filters) and a :class:`CrawlerService` (manual crawl), both
    injected after construction. The table is virtualized and paginated: the
    first page loads lazily on first show and additional pages are fetched on a
    background worker as the user scrolls (scales to 100k+ rows). Column widths
    are interactive, double-click auto-fits, and the full header layout persists
    across launches via :class:`HeaderStatePersister`.
Author: NewsFlow AI Team — Ingestion stream
Date: 2026-05-31
"""

from __future__ import annotations

import asyncio
import html as html_mod
import webbrowser
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import (
    QPoint,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QGuiApplication, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableView,
    QWidget,
)

from app_newsflow_legacy.core.constants import ArticleStatus, NewsCategory, category_display
from app_newsflow_legacy.core.i18n import tr
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.crawler_service import CrawlerService
from app_newsflow_legacy.services.extraction_stage import ArticleExtractionStage
from app_newsflow_legacy.services.news_feed_service import (
    FEED_PAGE_SIZE,
    ArticleDetail,
    ArticleFeedItem,
    NewsFeedService,
    SourceOption,
)
from app_newsflow_legacy.services.news_feed_settings import NewsFeedSettingsManager
from app_newsflow_legacy.ui.dialogs.full_article_dialog import FullArticleDialog
from app_newsflow_legacy.ui.pages.base_page import BasePage
from app_newsflow_legacy.ui.pages.news_feed_model import (
    DEFAULT_COLUMN_WIDTHS,
    SORTABLE_COLUMNS,
    Column,
    NewsFeedTableModel,
    StatusPillDelegate,
    ThumbnailDelegate,
    ViralScoreDelegate,
    article_status_label,
)
from app_newsflow_legacy.ui.widgets.article_detail_panel import ArticleDetailPanel
from app_newsflow_legacy.ui.widgets.article_viewer_panel import ArticleViewerPanel
from app_newsflow_legacy.ui.widgets.table_state import HeaderStatePersister
from app_newsflow_legacy.workers.crawl_worker import ManualCrawlWorker

logger = get_logger(__name__)

# Backwards-compatible alias kept for callers importing the page-level page size.
FEED_LIMIT = FEED_PAGE_SIZE

# Max number of article images rendered inline in the viewer panel. The full
# set is always available in the "View Full" reader dialog; the inline panel is
# capped so a photo-story with dozens of images stays responsive.
_VIEWER_GALLERY_LIMIT = 12

# Persisted header-state key for this table.
_HEADER_KEY = "news_feed/header"

# Row height (px) accommodating the thumbnail preview.
_ROW_HEIGHT = 56

# Debounce (ms) for the live search box so typing doesn't fire a query per key.
_SEARCH_DEBOUNCE_MS = 300

# Image loading is batched so one page refresh does not spawn a worker per row.
_IMAGE_BATCH_CONCURRENCY = 6
_THUMBNAIL_BATCH_LIMIT = 48
_IMAGE_PIXMAP_CACHE_LIMIT = 160

# Sentinel combo entry meaning "no filter on this dimension".
_ALL_LABEL_KEY = "common.all"


class NewsFeedPage(BasePage):
    """Three-panel News Feed workspace with crawl, filter, sort, and detail view.

    Constructed serviceless (placeholder-friendly for tests/early bring-up); the
    crawl action and data loading stay inert until :meth:`set_services` attaches
    a :class:`NewsFeedService` and/or :class:`CrawlerService`.
    """

    #: Emitted with a status message suitable for a toast.
    status_message = Signal(str)
    #: Emitted with the number of new articles after a crawl completes.
    crawl_finished = Signal(int)
    #: Emitted with the current feed total after articles are loaded or cleared.
    articles_changed = Signal(int)
    #: Emitted with an article id when the user requests video generation.
    #: Emitted with an article id when the user requests publishing.
    publish_requested = Signal(int)
    #: Emitted with an article id when an AI action (translate/rewrite) is asked.
    ai_action_requested = Signal(str, int)
    #: Emitted with a list of article ids for batch Rewrite (Req 22.3/22.4).
    batch_rewrite_requested = Signal(list)

    def __init__(
        self,
        *,
        crawler_service: CrawlerService | None = None,
        feed_service: NewsFeedService | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """Initialize the News Feed page.

        Args:
            crawler_service: Service used to run a manual crawl; optional.
            feed_service: Read service for listing/projecting articles; optional.
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self._crawler = crawler_service
        self._feed = feed_service
        self._extraction_stage: ArticleExtractionStage | None = None
        self._feed_settings: NewsFeedSettingsManager | None = None
        self._workers: list[Any] = []
        self._model = NewsFeedTableModel(self)
        self._loading_page = False
        self._detail_cache: dict[int, ArticleDetail] = {}
        self._full_dialogs: list[FullArticleDialog] = []
        self._image_pixmap_cache: OrderedDict[str, QPixmap] = OrderedDict()
        self._image_waiters: dict[str, list[Callable[[str, QPixmap], None]]] = {}
        self._image_inflight: set[str] = set()
        self._order_by = SORTABLE_COLUMNS[Column.CREATED]
        self._descending = True
        self._build_ui()
        self._set_crawl_enabled(self._crawler is not None)
        self._set_filter_enabled(self._feed is not None)

    # --- Construction --------------------------------------------------------

    def _build_ui(self) -> None:
        """Construct the static widget tree."""
        self._build_toolbar()
        self._build_filter_bar()
        self._build_panels()

    def _build_toolbar(self) -> None:
        """Build the heading + crawl controls row."""
        row = QHBoxLayout()
        self._heading = QLabel(tr("news_feed.title"))
        self._heading.setObjectName("PageTitle")
        row.addWidget(self._heading)
        row.addStretch(1)

        self.crawl_button = QPushButton(tr("news_feed.crawl_now"))
        self.crawl_button.setObjectName("Primary")
        self.crawl_button.clicked.connect(self.start_crawl)
        row.addWidget(self.crawl_button)

        self.settings_button = QPushButton(tr("news_feed.settings"))
        self.settings_button.setObjectName("Ghost")
        self.settings_button.clicked.connect(self.open_feed_settings)
        self.settings_button.setEnabled(False)
        row.addWidget(self.settings_button)

        self.clear_button = QPushButton(tr("news_feed.clear"))
        self.clear_button.setObjectName("Ghost")
        self.clear_button.clicked.connect(self.clear_articles)
        self.clear_button.setEnabled(False)
        row.addWidget(self.clear_button)

        self.refresh_button = QPushButton(tr("news_feed.refresh"))
        self.refresh_button.setObjectName("Ghost")
        self.refresh_button.clicked.connect(self.refresh)
        row.addWidget(self.refresh_button)

        self.progress_label = QLabel("")
        self.progress_label.setObjectName("Muted")
        row.addWidget(self.progress_label)
        self.content_layout.addLayout(row)

    def _build_filter_bar(self) -> None:
        """Build the keyword search + filter combos row."""
        row = QHBoxLayout()
        row.setSpacing(8)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(tr("news_feed.search_placeholder"))
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self._on_search_changed)
        row.addWidget(self.search_input, 1)

        self.source_filter = self._make_combo()
        self.category_filter = self._make_combo()
        self.status_filter = self._make_combo()
        self.language_filter = self._make_combo()
        self.country_filter = self._make_combo()
        self.opportunity_filter = self._make_combo()
        self.opportunity_filter.addItem("70+", 70.0)
        self.opportunity_filter.addItem("50+", 50.0)

        for category in NewsCategory:
            self.category_filter.addItem(category.label, category)
        for status in ArticleStatus:
            self.status_filter.addItem(
                article_status_label(status), status
            )

        self._lbl_source = QLabel(tr("news_feed.source"))
        self._lbl_category = QLabel(tr("news_feed.category"))
        self._lbl_status = QLabel(tr("news_feed.status"))
        self._lbl_lang = QLabel(tr("news_feed.lang"))
        self._lbl_country = QLabel(tr("news_feed.country"))
        self._lbl_opportunity = QLabel(tr("news_feed.opportunity"))
        row.addWidget(self._lbl_source)
        row.addWidget(self.source_filter)
        row.addWidget(self._lbl_category)
        row.addWidget(self.category_filter)
        row.addWidget(self._lbl_status)
        row.addWidget(self.status_filter)
        row.addWidget(self._lbl_lang)
        row.addWidget(self.language_filter)
        row.addWidget(self._lbl_country)
        row.addWidget(self.country_filter)
        row.addWidget(self._lbl_opportunity)
        row.addWidget(self.opportunity_filter)

        self.content_layout.addLayout(row)

        # Debounce timer for the search box.
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(_SEARCH_DEBOUNCE_MS)
        self._search_timer.timeout.connect(self.refresh)

        for combo in (
            self.source_filter,
            self.category_filter,
            self.status_filter,
            self.language_filter,
            self.country_filter,
            self.opportunity_filter,
        ):
            combo.currentIndexChanged.connect(self._on_filter_changed)

    def _make_combo(self) -> QComboBox:
        """Create a filter combo seeded with the ``All`` sentinel entry."""
        combo = QComboBox()
        combo.addItem(tr(_ALL_LABEL_KEY), None)
        combo.setMinimumWidth(120)
        return combo

    def _build_panels(self) -> None:
        """Build the three-panel splitter (table | detail | viewer)."""
        self._splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter.setObjectName("FeedSplitter")
        self._splitter.setChildrenCollapsible(False)

        self.table = QTableView()
        self.table.setModel(self._model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.setAlternatingRowColors(False)
        self.table.setShowGrid(False)
        self.table.setSortingEnabled(True)
        self.table.setWordWrap(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(_ROW_HEIGHT)
        self.table.setItemDelegateForColumn(
            int(Column.THUMBNAIL), ThumbnailDelegate(parent=self.table)
        )
        self.table.setItemDelegateForColumn(
            int(Column.VIRAL), ViralScoreDelegate(parent=self.table)
        )
        self.table.setItemDelegateForColumn(
            int(Column.STATUS), StatusPillDelegate(parent=self.table)
        )

        header = self.table.horizontalHeader()
        header.setSortIndicator(int(Column.CREATED), Qt.SortOrder.DescendingOrder)
        header.sortIndicatorChanged.connect(self._on_sort_changed)

        # Interactive, persistent column widths (fixes broken/non-persistent resize).
        self._header_state = HeaderStatePersister(
            self.table, key=_HEADER_KEY, default_widths=DEFAULT_COLUMN_WIDTHS
        )

        self.table.selectionModel().selectionChanged.connect(self._on_selection_changed)
        self.table.verticalScrollBar().valueChanged.connect(self._maybe_fetch_more)
        self.table.clicked.connect(self._on_table_clicked)

        # Panel 2: detail + actions.
        self.detail_panel = ArticleDetailPanel()
        self.detail_panel.open_source_requested.connect(self._open_article)
        self.detail_panel.copy_link_requested.connect(self._copy_link)
        self.detail_panel.translate_requested.connect(
            lambda aid: self.ai_action_requested.emit("translate", aid)
        )
        self.detail_panel.rewrite_requested.connect(
            lambda aid: self.ai_action_requested.emit("rewrite", aid)
        )

        # Panel 3: full article viewer.
        self.viewer_panel = ArticleViewerPanel()
        self.viewer_panel.open_original_requested.connect(self._open_article)
        self.viewer_panel.view_full_requested.connect(self._open_full_article)

        self._splitter.addWidget(self.table)
        self._splitter.addWidget(self.detail_panel)
        self._splitter.addWidget(self.viewer_panel)
        self._splitter.setStretchFactor(0, 5)
        self._splitter.setStretchFactor(1, 3)
        self._splitter.setStretchFactor(2, 4)
        self._splitter.setSizes([560, 320, 440])

        self.content_layout.addWidget(self._splitter, 1)

    # --- Enable/disable -------------------------------------------------------

    def _set_crawl_enabled(self, enabled: bool) -> None:
        """Enable or disable the crawl action."""
        self.crawl_button.setEnabled(enabled)

    def _set_filter_enabled(self, enabled: bool) -> None:
        """Enable or disable refresh and the filter controls."""
        self.refresh_button.setEnabled(enabled)
        self.search_input.setEnabled(enabled)
        for combo in (
            self.source_filter,
            self.category_filter,
            self.status_filter,
            self.language_filter,
            self.country_filter,
            self.opportunity_filter,
        ):
            combo.setEnabled(enabled)

    def set_services(
        self,
        *,
        crawler_service: CrawlerService | None = None,
        feed_service: NewsFeedService | None = None,
        extraction_stage: ArticleExtractionStage | None = None,
        feed_settings_manager: NewsFeedSettingsManager | None = None,
    ) -> None:
        """Attach the crawler service and/or feed service after construction.

        Args:
            crawler_service: Service used to run a manual crawl.
            feed_service: Read service for listing/projecting articles.
            extraction_stage: Optional stage run after a manual crawl to fetch
                and extract full article content (``NEW`` → ``EXTRACTED``).
            feed_settings_manager: Optional manager for the News Feed crawl
                settings (which sites/categories to pull and how many).
        """
        if crawler_service is not None:
            self._crawler = crawler_service
        if feed_service is not None:
            self._feed = feed_service
        if extraction_stage is not None:
            self._extraction_stage = extraction_stage
        if feed_settings_manager is not None:
            self._feed_settings = feed_settings_manager
        self._set_crawl_enabled(self._crawler is not None)
        self._set_filter_enabled(self._feed is not None)
        if hasattr(self, "settings_button"):
            self.settings_button.setEnabled(self._feed_settings is not None)
        if hasattr(self, "clear_button"):
            self.clear_button.setEnabled(self._feed is not None)
        if self.is_loaded:
            self._load_filter_options()
            self.refresh()

    # --- Lazy load / refresh --------------------------------------------------

    def retranslate_ui(self) -> None:
        """Update toolbar, filter labels, and search placeholder for the language."""
        self._heading.setText(tr("news_feed.title"))
        self.crawl_button.setText(tr("news_feed.crawl_now"))
        self.settings_button.setText(tr("news_feed.settings"))
        self.clear_button.setText(tr("news_feed.clear"))
        self.refresh_button.setText(tr("news_feed.refresh"))
        self.search_input.setPlaceholderText(tr("news_feed.search_placeholder"))
        self._lbl_source.setText(tr("news_feed.source"))
        self._lbl_category.setText(tr("news_feed.category"))
        self._lbl_status.setText(tr("news_feed.status"))
        self._lbl_lang.setText(tr("news_feed.lang"))
        self._lbl_country.setText(tr("news_feed.country"))
        self._lbl_opportunity.setText(tr("news_feed.opportunity"))
        self._retranslate_filter_options()
        self._model.refresh_headers()
        self.detail_panel.retranslate_ui()
        self.viewer_panel.retranslate_ui()

    def _retranslate_filter_options(self) -> None:
        """Refresh static filter labels after a language change."""
        for combo in (
            self.source_filter,
            self.category_filter,
            self.status_filter,
            self.language_filter,
            self.country_filter,
            self.opportunity_filter,
        ):
            if combo.count() > 0 and combo.itemData(0) is None:
                combo.setItemText(0, tr(_ALL_LABEL_KEY))
        for index in range(self.category_filter.count()):
            category = self.category_filter.itemData(index)
            if isinstance(category, NewsCategory):
                self.category_filter.setItemText(index, category.label)
        for index in range(self.status_filter.count()):
            status = self.status_filter.itemData(index)
            if isinstance(status, ArticleStatus):
                self.status_filter.setItemText(index, article_status_label(status))

    def on_first_show(self) -> None:
        """Lazily load the feed and filter options on first display (Req 15.7)."""
        self._load_filter_options()
        self.refresh()

    def refresh(self) -> None:
        """Reload the first page of articles for the current filters/sort."""
        if self._feed is None:
            return
        logger.info("News Feed: refreshing articles...")
        filters = self._current_filters()
        worker = self._spawn(lambda: self._load_first_page(filters))
        worker.finished_ok.connect(self._apply_first_page)
        worker.error.connect(self._emit_error)
        worker.start()

    async def _load_first_page(self, filters: dict[str, Any]) -> dict[str, Any]:
        """Load the first page of items and the total count for pagination.

        Args:
            filters: The active filter set.

        Returns:
            A mapping with ``items`` (first page) and ``total`` (row count).
        """
        assert self._feed is not None
        items, total = await asyncio.gather(
            self._feed.list_items(
                order_by=self._order_by,
                descending=self._descending,
                limit=FEED_PAGE_SIZE,
                offset=0,
                **filters,
            ),
            self._feed.count_items(**filters),
        )
        return {"items": items, "total": total}

    def _apply_first_page(self, payload: object) -> None:
        """Populate the model with the first page and total count.

        Args:
            payload: The mapping produced by :meth:`_load_first_page`.
        """
        if not isinstance(payload, dict):
            return
        items = payload.get("items")
        total = payload.get("total")
        if not isinstance(items, list):
            return
        typed = [i for i in items if isinstance(i, ArticleFeedItem)]
        feed_total = int(total) if isinstance(total, int) else len(typed)
        self._model.reset_items(typed, total=feed_total)
        self.detail_panel.clear()
        self.viewer_panel.clear()
        self._fetch_thumbnails()
        self.articles_changed.emit(feed_total)
        self.status_message.emit(
            tr("news_feed.loaded_articles", loaded=len(typed), total=self._model.total)
        )

    # --- Pagination -----------------------------------------------------------

    def _maybe_fetch_more(self, value: int) -> None:
        """Fetch the next page when the user scrolls near the bottom.

        Args:
            value: The vertical scrollbar position (unused; presence triggers
                the near-end check).
        """
        if self._feed is None or self._loading_page:
            return
        if not self._model.canFetchMore():
            return
        bar = self.table.verticalScrollBar()
        # Trigger when within ~3 rows of the end.
        if bar.maximum() <= 0 or value < bar.maximum() - 3:
            return
        self._fetch_next_page()

    def _fetch_next_page(self) -> None:
        """Load and append the next page of items on a background worker."""
        if self._feed is None or self._loading_page or not self._model.canFetchMore():
            return
        self._loading_page = True
        offset = self._model.loaded_count
        filters = self._current_filters()
        worker = self._spawn(lambda: self._load_page(filters, offset))
        worker.finished_ok.connect(self._append_page)
        worker.error.connect(self._on_page_error)
        worker.start()

    async def _load_page(self, filters: dict[str, Any], offset: int) -> list[Any]:
        """Load a single page of items at an offset.

        Args:
            filters: The active filter set.
            offset: The row offset to load from.

        Returns:
            The page of feed items.
        """
        assert self._feed is not None
        return await self._feed.list_items(
            order_by=self._order_by,
            descending=self._descending,
            limit=FEED_PAGE_SIZE,
            offset=offset,
            **filters,
        )

    def _append_page(self, items: object) -> None:
        """Append a fetched page to the model.

        Args:
            items: The page of items returned by the worker.
        """
        self._loading_page = False
        if not isinstance(items, list):
            return
        typed = [i for i in items if isinstance(i, ArticleFeedItem)]
        self._model.append_items(typed)
        self._fetch_thumbnails()

    def _on_page_error(self, message: str) -> None:
        """Reset the paging guard and surface a page-load error."""
        self._loading_page = False
        self._emit_error(message)

    # --- Filters & sorting ----------------------------------------------------

    def _current_filters(self) -> dict[str, Any]:
        """Collect the active filter values into a kwargs mapping."""
        search = self.search_input.text().strip() or None
        return {
            "search": search,
            "status": self.status_filter.currentData(),
            "category": self.category_filter.currentData(),
            "source_id": self.source_filter.currentData(),
            "language": self.language_filter.currentData(),
            "country": self.country_filter.currentData(),
            "min_opportunity_score": self.opportunity_filter.currentData(),
        }

    def _on_search_changed(self, _text: str) -> None:
        """Restart the debounce timer when the search text changes."""
        if self._feed is not None:
            self._search_timer.start()

    def _on_filter_changed(self, _index: int) -> None:
        """Reload when any filter combo changes."""
        if self._feed is not None and self.is_loaded:
            self.refresh()

    def _on_sort_changed(self, column: int, order: Qt.SortOrder) -> None:
        """Update the sort key/direction and reload from the backend.

        Args:
            column: The logical column the user clicked.
            order: The requested sort order.
        """
        try:
            sortable = SORTABLE_COLUMNS.get(Column(column))
        except ValueError:
            sortable = None
        if sortable is None:
            return
        self._order_by = sortable
        self._descending = order == Qt.SortOrder.DescendingOrder
        if self._feed is not None and self.is_loaded:
            self.refresh()

    def _load_filter_options(self) -> None:
        """Populate the source and language filter combos from the backend."""
        if self._feed is None:
            return
        worker = self._spawn(self._load_options)
        worker.finished_ok.connect(self._apply_filter_options)
        worker.error.connect(self._emit_error)
        worker.start()

    async def _load_options(self) -> dict[str, Any]:
        """Fetch the distinct sources, languages, and countries for the filters."""
        assert self._feed is not None
        options = await self._feed.filter_options()
        return {
            "sources": list(options.sources),
            "languages": list(options.languages),
            "countries": list(options.countries),
        }

    def _apply_filter_options(self, payload: object) -> None:
        """Apply fetched source/language/country options to the combos.

        Args:
            payload: The mapping produced by :meth:`_load_options`.
        """
        if not isinstance(payload, dict):
            return
        sources = payload.get("sources", [])
        languages = payload.get("languages", [])
        countries = payload.get("countries", [])
        self._repopulate_combo(
            self.source_filter,
            [(s.name, s.id) for s in sources if isinstance(s, SourceOption)],
        )
        self._repopulate_combo(
            self.language_filter,
            [(str(lang).upper(), str(lang)) for lang in languages],
        )
        self._repopulate_combo(
            self.country_filter,
            [(str(country), str(country)) for country in countries],
        )

    @staticmethod
    def _repopulate_combo(combo: QComboBox, entries: list[tuple[str, Any]]) -> None:
        """Rebuild a combo preserving the current selection where possible.

        Args:
            combo: The combo to repopulate.
            entries: ``(label, data)`` pairs to add after the ``All`` sentinel.
        """
        previous = combo.currentData()
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(tr(_ALL_LABEL_KEY), None)
        for label, data in entries:
            combo.addItem(label, data)
        index = combo.findData(previous)
        combo.setCurrentIndex(index if index >= 0 else 0)
        combo.blockSignals(False)

    # --- Selection / detail ---------------------------------------------------

    def _on_table_clicked(self, index: Any) -> None:
        """Toggle the row's checkbox when any column is clicked."""
        if not index.isValid():
            return
        # If the click is on the checkbox column itself, Qt already toggled it.
        if index.column() == int(Column.ID):
            return
        row = index.row()
        check_index = self._model.index(row, int(Column.ID))
        current_state = self._model.data(check_index, Qt.ItemDataRole.CheckStateRole)
        new_state = (
            Qt.CheckState.Unchecked
            if current_state == Qt.CheckState.Checked
            else Qt.CheckState.Checked
        )
        self._model.setData(check_index, new_state, Qt.ItemDataRole.CheckStateRole)

    def _on_selection_changed(self, *_args: Any) -> None:
        """Load and show the detail/viewer for the newly selected row."""
        item = self.selected_item()
        if item is None:
            self.detail_panel.clear()
            self.viewer_panel.clear()
            return
        # Immediate lightweight preview, then full detail from the backend.
        self.detail_panel.set_item(item)
        self.viewer_panel.set_item(item)
        if self._feed is not None:
            article_id = item.id
            worker = self._spawn(lambda: self._load_detail(article_id))
            worker.finished_ok.connect(self._apply_detail)
            worker.error.connect(self._emit_error)
            worker.start()

    def selected_item(self) -> ArticleFeedItem | None:
        """Return the currently selected feed item, if any."""
        indexes = self.table.selectionModel().selectedRows()
        if not indexes:
            return None
        return self._model.item_at(indexes[0].row())

    def selected_items(self) -> list[ArticleFeedItem]:
        """Return every feed item currently selected in the table."""
        checked = self._model.checked_items()
        if checked:
            return checked
        items: list[ArticleFeedItem] = []
        for index in self.table.selectionModel().selectedRows():
            item = self._model.item_at(index.row())
            if item is not None:
                items.append(item)
        return items

    def selected_ids(self) -> list[int]:
        """Return the article IDs of every selected row (Req 22.3)."""
        return [item.id for item in self.selected_items()]

    def _on_context_rewrite(self) -> None:
        """Handle the context-menu Rewrite action (Req 22.4).

        Emits batch_rewrite_requested with the full selection. Falls back to
        the single-article ai_action_requested for backward compatibility when
        only one article is selected.
        """
        ids = self.selected_ids()
        if not ids:
            return
        if len(ids) == 1:
            self.ai_action_requested.emit("rewrite", ids[0])
        else:
            self.batch_rewrite_requested.emit(ids)

    # --- Right-click "select by criteria" menu --------------------------------

    def _show_context_menu(self, pos: QPoint) -> None:
        """Show the right-click menu offering "select by criteria" actions.

        The menu lets the operator bulk-select every loaded row that shares a
        value with one of the criteria dimensions (source, category, status,
        language, country). Each criterion expands into a submenu listing the
        distinct values currently present in the table, with the matching row
        count shown alongside each entry.

        Args:
            pos: The click position in the table viewport's coordinates.
        """
        if self._model.loaded_count == 0:
            return

        menu = QMenu(self)

        # --- Rewrite action (Req 22.4): enqueue selected articles ---
        selected = self.selected_items()
        if selected:
            rewrite_label = tr("news_feed.ctx_rewrite")
            if len(selected) > 1:
                rewrite_label = f"{rewrite_label} ({len(selected)})"
            rewrite_action = menu.addAction(rewrite_label)
            rewrite_action.triggered.connect(self._on_context_rewrite)
            menu.addSeparator()

        select_all_action = menu.addAction(tr("news_feed.ctx_select_all"))
        select_all_action.setEnabled(self._model.loaded_count > 0)
        select_all_action.triggered.connect(self._select_all_loaded)

        select_menu = menu.addMenu(tr("news_feed.ctx_select_by"))

        # (translation key, attribute name, value->label formatter)
        criteria: list[tuple[str, str, Callable[[Any], str]]] = [
            ("news_feed.source", "source_name", lambda v: str(v) if v else "—"),
            ("news_feed.category", "category", lambda v: category_display(v) or "—"),
            (
                "news_feed.status",
                "status",
                lambda v: article_status_label(v)
                if isinstance(v, ArticleStatus)
                else str(v),
            ),
            ("news_feed.lang", "language", lambda v: str(v).upper() if v else "—"),
            ("news_feed.country", "country", lambda v: str(v) if v else "—"),
        ]

        any_values = False
        for label_key, attr, formatter in criteria:
            counts = self._distinct_values(attr)
            if not counts:
                continue
            any_values = True
            sub = select_menu.addMenu(tr(label_key))
            for value, count in counts:
                action = sub.addAction(f"{formatter(value)}  ({count})")
                action.triggered.connect(
                    lambda _checked=False, a=attr, v=value: self._select_by(a, v)
                )

        select_menu.setEnabled(any_values)
        viewport = self.table.viewport()
        origin = viewport if viewport is not None else self.table
        menu.exec(origin.mapToGlobal(pos))

    def _distinct_values(self, attr: str) -> list[tuple[Any, int]]:
        """Return distinct values of ``attr`` across loaded rows with counts.

        Args:
            attr: The :class:`ArticleFeedItem` attribute name to group by.

        Returns:
            ``(value, count)`` pairs sorted by descending count then label.
        """
        counts: dict[Any, int] = {}
        for row in range(self._model.loaded_count):
            item = self._model.item_at(row)
            if item is None:
                continue
            value = getattr(item, attr, None)
            if value is None or value == "":
                continue
            counts[value] = counts.get(value, 0) + 1
        return sorted(counts.items(), key=lambda kv: (-kv[1], str(kv[0])))

    def _select_by(self, attr: str, value: Any) -> None:
        """Check every loaded row whose ``attr`` equals ``value``.

        Args:
            attr: The :class:`ArticleFeedItem` attribute to match on.
            value: The value rows must equal to be selected.
        """
        # Clear existing checkboxes first.
        self._model.clear_checks()
        matched = 0
        for row in range(self._model.loaded_count):
            item = self._model.item_at(row)
            if item is None or getattr(item, attr, None) != value:
                continue
            check_index = self._model.index(row, int(Column.ID))
            self._model.setData(check_index, Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
            matched += 1

        if matched:
            self.table.scrollTo(self._model.index(0, 0))
        self.status_message.emit(tr("news_feed.selected_count", count=matched))

    def _select_all_loaded(self) -> None:
        """Check every loaded News Feed row for batch actions."""
        self._model.check_all_loaded()
        if self._model.loaded_count:
            self.table.scrollTo(self._model.index(0, 0))
        self.status_message.emit(
            tr("news_feed.selected_count", count=self._model.loaded_count)
        )

    async def _load_detail(self, article_id: int) -> ArticleDetail | None:
        """Load the full detail for an article id.

        Args:
            article_id: The article to load.

        Returns:
            The detail projection, or None.
        """
        assert self._feed is not None
        return await self._feed.get_detail(article_id)

    def _apply_detail(self, detail: object) -> None:
        """Apply a loaded detail to the panels if it is still the selection.

        Args:
            detail: The :class:`ArticleDetail` from the worker.
        """
        if not isinstance(detail, ArticleDetail):
            return
        current = self.detail_panel.current_item
        if current is not None and current.id != detail.item.id:
            return
        self._detail_cache[detail.item.id] = detail
        self.detail_panel.set_detail(detail)
        self.viewer_panel.set_detail(detail)
        self._fetch_viewer_images(detail.item.id, detail.images)
        self._refresh_open_dialog(detail)

    # --- Full-article reader --------------------------------------------------

    def _open_full_article(self, article_id: int) -> None:
        """Open the full-article reader for an article id (Req: View Full).

        Uses the cached detail when available for an instant open; otherwise
        loads it on a background worker first. Every image is then fetched and
        streamed into the dialog as it decodes.

        Args:
            article_id: The article to display in full.
        """
        detail = self._detail_cache.get(article_id)
        if detail is not None:
            self._show_full_dialog(detail)
            return
        if self._feed is None:
            self.status_message.emit(tr("news_feed.no_url"))
            return
        worker = self._spawn(lambda: self._load_detail(article_id))
        worker.finished_ok.connect(self._open_full_from_loaded)
        worker.error.connect(self._emit_error)
        worker.start()

    def _open_full_from_loaded(self, detail: object) -> None:
        """Open the reader once a detail finishes loading from the backend."""
        if not isinstance(detail, ArticleDetail):
            return
        self._detail_cache[detail.item.id] = detail
        self._show_full_dialog(detail)

    def _show_full_dialog(self, detail: ArticleDetail) -> None:
        """Construct, track, and show a full-article dialog for a detail."""
        dialog = FullArticleDialog(detail, parent=self)
        dialog.open_original_requested.connect(self._open_article)
        dialog.finished.connect(lambda _result, dlg=dialog: self._drop_dialog(dlg))
        self._full_dialogs.append(dialog)
        for url in dialog.image_urls:
            self._fetch_dialog_image(dialog, url)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _refresh_open_dialog(self, detail: ArticleDetail) -> None:
        """Feed freshly-loaded images into an already-open dialog, if any."""
        for dialog in self._full_dialogs:
            if dialog.current_article_id == detail.item.id:
                for url in dialog.image_urls:
                    self._fetch_dialog_image(dialog, url)

    def _fetch_dialog_image(self, dialog: FullArticleDialog, url: str) -> None:
        """Download an image and stream it into the open reader dialog."""
        self._fetch_pixmaps(
            [(url, lambda _key, pixmap, dlg=dialog, u=url: self._apply_dialog_pixmap(dlg, u, pixmap))]
        )

    def _apply_dialog_pixmap(
        self, dialog: FullArticleDialog, url: str, pixmap: QPixmap
    ) -> None:
        """Hand a decoded pixmap to an open reader dialog if it is still live."""
        if dialog not in self._full_dialogs or pixmap.isNull():
            return
        dialog.add_image(url, pixmap)

    def _apply_dialog_image(
        self, dialog: FullArticleDialog, url: str, data: object
    ) -> None:
        """Decode bytes into a pixmap and hand them to the dialog if still open."""
        if dialog not in self._full_dialogs:
            return
        if not isinstance(data, bytes | bytearray) or not data:
            return
        pixmap = QPixmap()
        if pixmap.loadFromData(bytes(data)):
            self._remember_image_pixmap(url, pixmap)
            self._apply_dialog_pixmap(dialog, url, pixmap)

    def _drop_dialog(self, dialog: FullArticleDialog) -> None:
        """Stop tracking a closed dialog so it can be garbage-collected."""
        if dialog in self._full_dialogs:
            self._full_dialogs.remove(dialog)
        dialog.deleteLater()

    # --- Thumbnails / images --------------------------------------------------

    def _fetch_thumbnails(self) -> None:
        """Decode thumbnails for newly loaded rows in the background."""
        requests: list[tuple[str, Callable[[str, QPixmap], None]]] = []
        for item in self._model.rows_missing_thumbnails()[:_THUMBNAIL_BATCH_LIMIT]:
            if item.thumbnail:
                requests.append(
                    (
                        item.thumbnail,
                        lambda _key, pixmap, aid=item.id: self._apply_thumbnail_pixmap(
                            aid,
                            pixmap,
                        ),
                    )
                )
        self._fetch_pixmaps(requests)

    def _fetch_thumbnail(self, article_id: int, url: str) -> None:
        """Download and decode a single thumbnail on a background worker."""
        self._fetch_pixmaps(
            [
                (
                    url,
                    lambda _key, pixmap, aid=article_id: self._apply_thumbnail_pixmap(
                        aid,
                        pixmap,
                    ),
                )
            ]
        )

    def _apply_thumbnail_pixmap(self, article_id: int, pixmap: QPixmap) -> None:
        """Attach a decoded thumbnail pixmap to the model."""
        if not pixmap.isNull():
            self._model.set_thumbnail(article_id, pixmap)

    def _apply_thumbnail(self, article_id: int, data: object) -> None:
        """Decode downloaded bytes into a pixmap and attach it to the model."""
        if not isinstance(data, bytes | bytearray) or not data:
            return
        pixmap = QPixmap()
        if pixmap.loadFromData(bytes(data)):
            self._apply_thumbnail_pixmap(article_id, pixmap)

    def _fetch_viewer_images(self, article_id: int, urls: list[str]) -> None:
        """Download the article's gallery images for the inline viewer panel.

        Only the images for the current selection are fetched, capped to a
        sensible number so a photo-story with dozens of images does not spawn an
        unbounded number of workers (the full set remains available in the
        "View Full" reader dialog).

        Args:
            article_id: The owning article id.
            urls: Ordered image URLs to display inline.
        """
        requests = [
            (
                url,
                lambda _key, pixmap, aid=article_id, u=url: self._apply_viewer_pixmap(
                    aid,
                    u,
                    pixmap,
                ),
            )
            for url in urls[:_VIEWER_GALLERY_LIMIT]
            if url
        ]
        self._fetch_pixmaps(requests)

    def _apply_viewer_pixmap(self, article_id: int, url: str, pixmap: QPixmap) -> None:
        """Add a decoded gallery pixmap to the inline viewer if still selected."""
        current = self.viewer_panel.current_item
        if current is None or current.id != article_id or pixmap.isNull():
            return
        self.viewer_panel.add_image(url, pixmap)

    def _apply_viewer_image(self, article_id: int, url: str, data: object) -> None:
        """Decode a downloaded gallery image and add it to the viewer panel."""
        if not isinstance(data, bytes | bytearray) or not data:
            return
        pixmap = QPixmap()
        if pixmap.loadFromData(bytes(data)):
            self._remember_image_pixmap(url, pixmap)
            self._apply_viewer_pixmap(article_id, url, pixmap)

    @staticmethod
    def _image_cache_key(url: str) -> str:
        """Normalize image URLs for cache/in-flight de-duplication."""
        return html_mod.unescape(url).strip()

    def _cached_image_pixmap(self, key: str) -> QPixmap | None:
        """Return a cached image pixmap and refresh its LRU position."""
        pixmap = self._image_pixmap_cache.get(key)
        if pixmap is None:
            return None
        self._image_pixmap_cache.move_to_end(key)
        return pixmap

    def _remember_image_pixmap(self, url: str, pixmap: QPixmap) -> None:
        """Cache a decoded pixmap using the normalized URL key."""
        if pixmap.isNull():
            return
        key = self._image_cache_key(url)
        if not key:
            return
        self._image_pixmap_cache[key] = pixmap
        self._image_pixmap_cache.move_to_end(key)
        while len(self._image_pixmap_cache) > _IMAGE_PIXMAP_CACHE_LIMIT:
            self._image_pixmap_cache.popitem(last=False)

    def _fetch_pixmaps(
        self,
        requests: list[tuple[str, Callable[[str, QPixmap], None]]],
    ) -> None:
        """Fetch image URLs as a single de-duplicated batch.

        Args:
            requests: ``(url, callback)`` pairs. The callback runs on the UI
                thread with the normalized cache key and decoded pixmap.
        """
        if not requests:
            return
        urls_to_download: list[str] = []
        for url, callback in requests:
            key = self._image_cache_key(url)
            if not key:
                continue
            cached = self._cached_image_pixmap(key)
            if cached is not None:
                callback(key, cached)
                continue
            self._image_waiters.setdefault(key, []).append(callback)
            if key in self._image_inflight:
                continue
            self._image_inflight.add(key)
            urls_to_download.append(key)
        if not urls_to_download:
            return

        batch = tuple(urls_to_download)
        worker = self._spawn(lambda urls=batch: _download_images(list(urls)))
        worker.finished_ok.connect(self._apply_image_batch)
        worker.error.connect(
            lambda _message, urls=batch: self._on_image_batch_error(urls)
        )
        worker.start()

    def _apply_image_batch(self, payload: object) -> None:
        """Decode a completed image batch and notify all waiting consumers."""
        if not isinstance(payload, dict):
            return
        for key, data in payload.items():
            if not isinstance(key, str):
                continue
            self._image_inflight.discard(key)
            callbacks = self._image_waiters.pop(key, [])
            if not isinstance(data, bytes | bytearray) or not data:
                continue
            pixmap = QPixmap()
            if not pixmap.loadFromData(bytes(data)):
                continue
            self._remember_image_pixmap(key, pixmap)
            for callback in callbacks:
                callback(key, pixmap)

    def _on_image_batch_error(self, urls: tuple[str, ...]) -> None:
        """Clear in-flight image state after a non-fatal batch failure."""
        for key in urls:
            self._image_inflight.discard(key)
            self._image_waiters.pop(key, None)

    # --- Per-article actions --------------------------------------------------

    def _open_article(self, article_id: int) -> None:
        """Open an article's original URL in the default browser (Req: Open)."""
        item = self._find_item(article_id)
        if item is None or not item.url:
            self.status_message.emit(tr("news_feed.no_url"))
            return
        try:
            webbrowser.open(item.url)
            self.status_message.emit(tr("news_feed.opened_in_browser"))
        except Exception as exc:  # pragma: no cover - platform dependent
            self._emit_error(tr("news_feed.open_browser_failed", message=exc))

    def _copy_link(self, article_id: int) -> None:
        """Copy an article's original URL to the clipboard."""
        item = self._find_item(article_id)
        if item is None or not item.url:
            self.status_message.emit(tr("news_feed.no_url"))
            return
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(item.url)
            self.status_message.emit(tr("news_feed.link_copied"))

    def _find_item(self, article_id: int) -> ArticleFeedItem | None:
        """Return a loaded item by id (prefers the current selection)."""
        current = self.detail_panel.current_item
        if current is not None and current.id == article_id:
            return current
        for row in range(self._model.loaded_count):
            item = self._model.item_at(row)
            if item is not None and item.id == article_id:
                return item
        return None

    # --- Crawl (background) ---------------------------------------------------

    def start_crawl(self) -> None:
        """Run a manual crawl on a background worker (Req 4.3, 4.7)."""
        if self._crawler is None:
            self._emit_error(tr("news_feed.crawl_unavailable"))
            return
        logger.info("News Feed: starting manual crawl...")
        self.crawl_button.setEnabled(False)
        self.progress_label.setText(tr("news_feed.crawling"))
        worker = ManualCrawlWorker(
            self._crawler,
            extraction_stage=self._extraction_stage,
            feed_settings_manager=self._feed_settings,
        )
        worker.progress.connect(self._on_crawl_progress)
        worker.extract_progress.connect(self._on_extract_progress)
        worker.finished_ok.connect(self._on_crawl_finished)
        worker.error.connect(self._on_crawl_error)
        self._track(worker)
        worker.start()

    def _on_crawl_progress(self, parsed: int, total: int) -> None:
        """Reflect per-article crawl progress in real time (Req 4.7)."""
        self.progress_label.setText(tr("news_feed.crawl_progress", parsed=parsed, total=total))

    def _on_extract_progress(self, done: int, total: int) -> None:
        """Reflect per-article extraction progress after the crawl phase."""
        self.progress_label.setText(tr("news_feed.extract_progress", done=done, total=total))

    def _on_crawl_finished(self, created: int) -> None:
        """Handle crawl completion: refresh the feed and report the result."""
        logger.info("News Feed: crawl complete, %d new article(s).", created)
        self.progress_label.setText(tr("news_feed.crawl_complete", count=created))
        self.crawl_button.setEnabled(self._crawler is not None)
        self.crawl_finished.emit(created)
        self.status_message.emit(tr("news_feed.crawl_complete", count=created))
        if self._feed is not None:
            self._load_filter_options()
            self.refresh()

    def _on_crawl_error(self, message: str) -> None:
        """Handle a crawl failure by re-enabling the button and reporting it."""
        self.crawl_button.setEnabled(self._crawler is not None)
        self.progress_label.setText(tr("news_feed.crawl_failed"))
        self._emit_error(message)

    # --- Feed settings --------------------------------------------------------

    def open_feed_settings(self) -> None:
        """Load the News Feed settings and open the editor dialog."""
        if self._feed_settings is None:
            self._emit_error(tr("news_feed.settings_unavailable"))
            return
        manager = self._feed_settings
        worker = self._spawn(manager.load)
        worker.finished_ok.connect(self._show_feed_settings_dialog)
        worker.error.connect(self._emit_error)
        worker.start()

    def _show_feed_settings_dialog(self, settings: object) -> None:
        """Open the settings dialog pre-filled with the loaded settings.

        Args:
            settings: The loaded :class:`NewsFeedSettings`.
        """
        from app_newsflow_legacy.services.news_feed_settings import NewsFeedSettings
        from app_newsflow_legacy.ui.widgets.news_feed_settings_dialog import NewsFeedSettingsDialog

        if not isinstance(settings, NewsFeedSettings):
            return
        dialog = NewsFeedSettingsDialog(settings, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._save_feed_settings(dialog.result_settings())

    def _save_feed_settings(self, settings: object) -> None:
        """Persist edited settings on a background worker.

        Args:
            settings: The :class:`NewsFeedSettings` to save.
        """
        from app_newsflow_legacy.services.news_feed_settings import NewsFeedSettings

        if self._feed_settings is None or not isinstance(settings, NewsFeedSettings):
            return
        manager = self._feed_settings
        worker = self._spawn(lambda: manager.save(settings))
        worker.finished_ok.connect(
            lambda _result: self.status_message.emit(tr("news_feed.settings_saved"))
        )
        worker.error.connect(self._emit_error)
        worker.start()

    # --- Clear articles -------------------------------------------------------

    def clear_articles(self) -> None:
        """Delete every stored article after operator confirmation."""
        if self._feed is None:
            self._emit_error(tr("news_feed.crawl_unavailable"))
            return
        confirm = QMessageBox.question(
            self,
            tr("news_feed.clear_title"),
            tr("news_feed.clear_confirm"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        feed = self._feed
        self.clear_button.setEnabled(False)
        worker = self._spawn(feed.clear_articles)
        worker.finished_ok.connect(self._on_articles_cleared)
        worker.error.connect(self._on_clear_error)
        worker.start()

    def _on_articles_cleared(self, count: object) -> None:
        """Refresh the (now empty) feed and report how many were removed."""
        self.clear_button.setEnabled(self._feed is not None)
        removed = count if isinstance(count, int) else 0
        self._model.reset_items([], total=0)
        self.detail_panel.clear()
        self.viewer_panel.clear()
        self._detail_cache.clear()
        self.articles_changed.emit(0)
        self.status_message.emit(tr("news_feed.cleared", count=removed))
        self.refresh()

    def _on_clear_error(self, message: str) -> None:
        """Re-enable the clear action and surface a clear failure."""
        self.clear_button.setEnabled(self._feed is not None)
        self._emit_error(message)

    # --- Worker plumbing ------------------------------------------------------

    def _emit_error(self, message: str) -> None:
        """Surface an error via the status signal."""
        self.status_message.emit(tr("common.error", message=message))

    def _spawn(self, coro_factory: Any) -> Any:
        """Create and track a CallableWorker for an ad-hoc coroutine.

        Args:
            coro_factory: Zero-arg callable returning a coroutine.

        Returns:
            The tracked worker (not yet started).
        """
        from app_newsflow_legacy.workers.base_worker import CallableWorker

        worker = CallableWorker(coro_factory)
        self._track(worker)
        return worker

    def _track(self, worker: Any) -> None:
        """Keep a reference to a worker and drop it when finished."""
        self._workers.append(worker)

        def _cleanup() -> None:
            if worker in self._workers:
                self._workers.remove(worker)

        worker.finished.connect(_cleanup)


async def _download_images(urls: list[str]) -> dict[str, bytes | None]:
    """Fetch many images with bounded concurrency and a shared HTTP client."""
    unique_urls = list(dict.fromkeys(_normalise_image_url(url) for url in urls if url))
    results: dict[str, bytes | None] = {}
    if not unique_urls:
        return results

    remote_urls = [url for url in unique_urls if url.startswith(("http://", "https://"))]
    semaphore = asyncio.Semaphore(_IMAGE_BATCH_CONCURRENCY)
    client: Any | None = None
    if remote_urls:
        import httpx

        client = httpx.AsyncClient(timeout=15.0, follow_redirects=True)

    async def _fetch_one(url: str) -> tuple[str, bytes | None]:
        async with semaphore:
            return url, await _download_image(url, client=client)

    try:
        for url, data in await asyncio.gather(*(_fetch_one(url) for url in unique_urls)):
            results[url] = data
    finally:
        if client is not None:
            await client.aclose()
    return results

def _normalise_image_url(url: str) -> str:
    """Decode HTML entities and trim image URLs before fetching/caching."""
    return html_mod.unescape(url).strip()

async def _download_image(url: str, *, client: Any | None = None) -> bytes | None:
    """Fetch image bytes for a thumbnail/lead image, tolerating failures.

    Args:
        url: The image URL (may be remote http(s) or a local file path).

    Returns:
        The raw image bytes, or None when the fetch fails or the URL is empty.
    """
    if not url:
        return None
    # Decode HTML entities like &amp; -> & to ensure CDN signature is valid
    url = _normalise_image_url(url)
    if url.startswith(("http://", "https://")):
        try:
            import httpx

            if client is not None:
                response = await client.get(url)
                response.raise_for_status()
                return response.content
            async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as own_client:
                response = await own_client.get(url)
                response.raise_for_status()
                return response.content
        except Exception as exc:  # pragma: no cover - network dependent
            logger.debug("Thumbnail fetch failed for %s: %s", url, exc)
            return None
    # Treat anything else as a local filesystem path.
    try:
        from pathlib import Path

        path = Path(url)
        if path.is_file():
            return path.read_bytes()
    except Exception as exc:  # pragma: no cover - filesystem dependent
        logger.debug("Local thumbnail read failed for %s: %s", url, exc)
    return None


__all__ = ["FEED_LIMIT", "NewsFeedPage"]
