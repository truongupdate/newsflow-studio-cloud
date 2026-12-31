"""News Feed settings dialog.

File: app/ui/widgets/news_feed_settings_dialog.py
Purpose: Let the operator choose which Vietnamese outlets and categories
    ("chuyên mục") the crawler pulls from, and cap how many articles each source
    contributes per crawl. The dialog is a pure view over a
    :class:`~app.services.news_feed_settings.NewsFeedSettings` value: it renders
    the verified :data:`~app.services.feed_catalog.FEED_CATALOG`, pre-checks the
    current selection, and returns the edited settings via :meth:`result_settings`.
Author: NewsFlow AI Team — Ingestion stream
Date: 2026-06-01
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app_newsflow_legacy.core.i18n import tr
from app_newsflow_legacy.services.feed_catalog import FEED_CATALOG
from app_newsflow_legacy.services.news_feed_settings import NewsFeedSettings, SourceSelection

__all__ = ["NewsFeedSettingsDialog"]

# Spin box sentinel: 0 articles means "no per-source cap".
_UNLIMITED = 0
_MAX_ARTICLES_CAP = 1000


class _SourceBlock(QGroupBox):
    """One outlet's enable toggle plus its category checkboxes."""

    def __init__(self, source_key: str, parent: QWidget | None = None) -> None:
        """Build the block for a catalogued source.

        Args:
            source_key: The catalog source identifier.
            parent: Optional parent widget.
        """
        from app_newsflow_legacy.services.feed_catalog import catalog_source

        source = catalog_source(source_key)
        title = source.name if source is not None else source_key
        super().__init__(title, parent)
        self._source_key = source_key
        self._category_boxes: dict[str, QCheckBox] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(8)

        header = QHBoxLayout()
        self._enable_box = QCheckBox(tr("news_feed.settings_enable_source"))
        self._enable_box.setChecked(True)
        self._enable_box.toggled.connect(self._on_enable_toggled)
        header.addWidget(self._enable_box)
        header.addStretch(1)
        self._all_button = QPushButton(tr("news_feed.settings_select_all"))
        self._all_button.setObjectName("Ghost")
        self._all_button.clicked.connect(lambda: self._set_all_categories(True))
        header.addWidget(self._all_button)
        self._none_button = QPushButton(tr("news_feed.settings_clear"))
        self._none_button.setObjectName("Ghost")
        self._none_button.clicked.connect(lambda: self._set_all_categories(False))
        header.addWidget(self._none_button)
        layout.addLayout(header)

        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(4)
        categories = source.categories if source is not None else ()
        columns = 3
        for index, category in enumerate(categories):
            box = QCheckBox(category.label)
            self._category_boxes[category.slug] = box
            grid.addWidget(box, index // columns, index % columns)
        layout.addLayout(grid)

    def _on_enable_toggled(self, enabled: bool) -> None:
        """Enable/disable the category controls with the source toggle."""
        for box in self._category_boxes.values():
            box.setEnabled(enabled)
        self._all_button.setEnabled(enabled)
        self._none_button.setEnabled(enabled)

    def _set_all_categories(self, checked: bool) -> None:
        """Check or uncheck every category in this block."""
        for box in self._category_boxes.values():
            box.setChecked(checked)

    def apply_selection(self, selection: SourceSelection) -> None:
        """Pre-fill the controls from a persisted selection.

        Args:
            selection: The stored selection for this source.
        """
        self._enable_box.setChecked(selection.enabled)
        chosen = set(selection.categories)
        for slug, box in self._category_boxes.items():
            box.setChecked(slug in chosen)
        self._on_enable_toggled(selection.enabled)

    def current_selection(self) -> SourceSelection:
        """Return the selection currently expressed by the controls."""
        categories = [slug for slug, box in self._category_boxes.items() if box.isChecked()]
        return SourceSelection(enabled=self._enable_box.isChecked(), categories=categories)

    @property
    def source_key(self) -> str:
        """Return the source identifier this block edits."""
        return self._source_key


class NewsFeedSettingsDialog(QDialog):
    """Modal dialog to edit which sites/categories/how-many the crawler pulls."""

    def __init__(self, settings: NewsFeedSettings, parent: QWidget | None = None) -> None:
        """Build the dialog pre-filled from ``settings``.

        Args:
            settings: The current News Feed settings to edit.
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self.setWindowTitle(tr("news_feed.settings_title"))
        self.setModal(True)
        self.resize(640, 620)
        self._blocks: list[_SourceBlock] = []
        self._build_ui()
        self._apply_settings(settings)

    def _build_ui(self) -> None:
        """Construct the dialog widget tree."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        intro = QLabel(tr("news_feed.settings_intro"))
        intro.setObjectName("Muted")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        max_row = QHBoxLayout()
        max_label = QLabel(tr("news_feed.settings_max_articles"))
        max_row.addWidget(max_label)
        self._max_spin = QSpinBox()
        self._max_spin.setRange(_UNLIMITED, _MAX_ARTICLES_CAP)
        self._max_spin.setSpecialValueText(tr("news_feed.settings_unlimited"))
        self._max_spin.setSingleStep(10)
        max_row.addWidget(self._max_spin)
        max_row.addStretch(1)
        layout.addLayout(max_row)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        host = QWidget()
        scroll.setWidget(host)
        host_layout = QVBoxLayout(host)
        host_layout.setContentsMargins(0, 0, 0, 0)
        host_layout.setSpacing(12)
        for source in FEED_CATALOG:
            block = _SourceBlock(source.key)
            self._blocks.append(block)
            host_layout.addWidget(block)
        host_layout.addStretch(1)
        layout.addWidget(scroll, 1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(
            tr("news_feed.settings_save")
        )
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(
            tr("news_feed.settings_cancel")
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons, alignment=Qt.AlignmentFlag.AlignRight)

    def _apply_settings(self, settings: NewsFeedSettings) -> None:
        """Pre-fill all controls from ``settings``."""
        self._max_spin.setValue(max(_UNLIMITED, settings.max_articles_per_source))
        for block in self._blocks:
            selection = settings.sources.get(block.source_key, SourceSelection())
            block.apply_selection(selection)

    def result_settings(self) -> NewsFeedSettings:
        """Return the settings expressed by the dialog's current controls."""
        sources = {block.source_key: block.current_selection() for block in self._blocks}
        return NewsFeedSettings(
            sources=sources,
            max_articles_per_source=int(self._max_spin.value()),
        )
