"""Article detail panel (News Feed, Panel 2).

File: app/ui/widgets/article_detail_panel.py
Purpose: Show the structured metadata of the selected article (source, author,
    published/created times, original URL, category, tags, word count, language,
    country, RSS feed) and the per-article action buttons (Open Source, Copy
    Link, Translate, Rewrite). The panel is a pure view:
    it emits signals for each action and the owning page wires them to services,
    so the panel itself has no service dependencies and is unit-testable.
Author: NewsFlow AI Team — Ingestion stream
Date: 2026-05-31
"""

from __future__ import annotations

import html
from datetime import datetime

from PySide6.QtCore import Qt, Signal, SignalInstance
from PySide6.QtWidgets import (
    QFormLayout,
    QFrame,
    QGridLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app_newsflow_legacy.core.constants import category_display
from app_newsflow_legacy.core.i18n import tr
from app_newsflow_legacy.services.news_feed_service import ArticleDetail, ArticleFeedItem
from app_newsflow_legacy.ui.pages.news_feed_model import article_status_label

__all__ = ["ArticleDetailPanel"]


def _format_dt(value: datetime | None) -> str:
    """Render a timestamp as ``YYYY-MM-DD HH:MM`` (em dash when None)."""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    return "—"


def _or_dash(value: str) -> str:
    """Return the value or an em dash when empty."""
    return value if value else "—"


def _fact_check_label(value: str) -> str:
    """Return a translated fact-check status label."""
    raw = value.strip()
    if not raw:
        return _or_dash("")
    return tr(f"fact_check_status.{raw}")

def _links_html(urls: list[str]) -> str:
    """Render URLs as clickable rich-text anchors for QLabel."""
    links: list[str] = []
    for url in urls:
        value = url.strip()
        if not value:
            continue
        safe = html.escape(value, quote=True)
        links.append(f'<a href="{safe}">{safe}</a>')
    return "<br/>".join(links)

class ArticleDetailPanel(QWidget):
    """Structured metadata + action buttons for the selected article.

    The panel renders an empty-state message until :meth:`set_item` (and
    optionally :meth:`set_detail`) is called. Action buttons stay disabled while
    no article is selected and emit their corresponding signal carrying the
    article id when clicked.
    """

    #: Emitted with the article id when "Open Source" is clicked.
    open_source_requested = Signal(int)
    #: Emitted with the article id when "Copy Link" is clicked.
    copy_link_requested = Signal(int)
    #: Emitted with the article id when "Translate" is clicked.
    translate_requested = Signal(int)
    #: Emitted with the article id when "Rewrite" is clicked.
    rewrite_requested = Signal(int)
    def __init__(self, parent: QWidget | None = None) -> None:
        """Initialize the (empty) detail panel.

        Args:
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self._item: ArticleFeedItem | None = None
        self._value_labels: dict[str, QLabel] = {}
        self._field_labels: dict[str, QLabel] = {}
        self._action_buttons: list[QPushButton] = []
        self._build_ui()
        self._set_actions_enabled(False)

    def _build_ui(self) -> None:
        """Construct the static widget tree."""
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        outer.addWidget(scroll, 1)

        host = QWidget()
        scroll.setWidget(host)
        layout = QVBoxLayout(host)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(12)

        self._heading = QLabel(tr("article_detail.title"))
        self._heading.setObjectName("PageTitle")
        layout.addWidget(self._heading)

        self._empty_label = QLabel(tr("article_detail.empty"))
        self._empty_label.setObjectName("Muted")
        self._empty_label.setWordWrap(True)
        layout.addWidget(self._empty_label)

        # Metadata form.
        self._meta_frame = QFrame()
        self._meta_frame.setObjectName("Card")
        meta_layout = QVBoxLayout(self._meta_frame)
        meta_layout.setContentsMargins(14, 14, 14, 14)
        meta_layout.setSpacing(8)

        self._title_label = QLabel("")
        self._title_label.setWordWrap(True)
        title_font = self._title_label.font()
        title_font.setBold(True)
        title_font.setPointSize(title_font.pointSize() + 1)
        self._title_label.setFont(title_font)
        meta_layout.addWidget(self._title_label)

        form = QFormLayout()
        form.setSpacing(7)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        for key, label in (
            ("source", tr("article_detail.field_source")),
            ("author", tr("article_detail.field_author")),
            ("published", tr("article_detail.field_published")),
            ("created", tr("article_detail.field_created")),
            ("category", tr("article_detail.field_category")),
            ("status", tr("article_detail.field_status")),
            ("language", tr("article_detail.field_language")),
            ("country", tr("article_detail.field_country")),
            ("word_count", tr("article_detail.field_word_count")),
            ("viral", tr("article_detail.field_viral")),
            ("fact_check", tr("article_detail.field_fact_check")),
            ("tags", tr("article_detail.field_tags")),
        ):
            value = QLabel("—")
            value.setWordWrap(True)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self._value_labels[key] = value
            field_label = self._muted(label)
            self._field_labels[key] = field_label
            form.addRow(field_label, value)

        self._video_label = QLabel(_or_dash(""))
        self._video_label.setWordWrap(True)
        self._video_label.setOpenExternalLinks(True)
        self._video_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextBrowserInteraction
        )
        self._value_labels["videos"] = self._video_label
        self._video_field_label = self._muted(tr("article_detail.field_videos"))
        self._field_labels["videos"] = self._video_field_label
        form.addRow(self._video_field_label, self._video_label)

        # Original URL gets its own selectable, wrapping row.
        self._url_label = QLabel("—")
        self._url_label.setWordWrap(True)
        self._url_label.setOpenExternalLinks(True)
        self._url_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextBrowserInteraction
        )
        self._url_field_label = self._muted(tr("article_detail.field_original_url"))
        form.addRow(self._url_field_label, self._url_label)

        self._rss_label = QLabel("—")
        self._rss_label.setWordWrap(True)
        self._rss_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self._rss_field_label = self._muted(tr("article_detail.field_rss_feed"))
        form.addRow(self._rss_field_label, self._rss_label)

        meta_layout.addLayout(form)
        layout.addWidget(self._meta_frame)

        # Action buttons grid (2 columns).
        self._actions_frame = QFrame()
        self._actions_frame.setObjectName("Card")
        actions_layout = QVBoxLayout(self._actions_frame)
        actions_layout.setContentsMargins(14, 14, 14, 14)
        actions_layout.setSpacing(8)

        self._actions_title = QLabel(tr("article_detail.actions"))
        actions_title = self._actions_title
        actions_title.setObjectName("GroupLabel")
        actions_layout.addWidget(actions_title)

        grid = QGridLayout()
        grid.setSpacing(8)
        self._open_button = self._make_action(
            tr("article_detail.action_open_source"), self.open_source_requested
        )
        self._copy_button = self._make_action(
            tr("article_detail.action_copy_link"), self.copy_link_requested
        )
        self._translate_button = self._make_action(
            tr("article_detail.action_translate"), self.translate_requested
        )
        self._rewrite_button = self._make_action(
            tr("article_detail.action_rewrite"), self.rewrite_requested
        )
        grid.addWidget(self._open_button, 0, 0)
        grid.addWidget(self._copy_button, 0, 1)
        grid.addWidget(self._translate_button, 1, 0)
        grid.addWidget(self._rewrite_button, 1, 1)
        actions_layout.addLayout(grid)
        layout.addWidget(self._actions_frame)
        layout.addStretch(1)

        self._set_detail_visible(False)

    def retranslate_ui(self) -> None:
        """Refresh static labels for the active UI language."""
        self._heading.setText(tr("article_detail.title"))
        self._empty_label.setText(tr("article_detail.empty"))
        for key, label in self._field_labels.items():
            label.setText(tr(f"article_detail.field_{key}"))
        self._url_field_label.setText(tr("article_detail.field_original_url"))
        self._rss_field_label.setText(tr("article_detail.field_rss_feed"))
        self._actions_title.setText(tr("article_detail.actions"))
        self._open_button.setText(tr("article_detail.action_open_source"))
        self._copy_button.setText(tr("article_detail.action_copy_link"))
        self._translate_button.setText(tr("article_detail.action_translate"))
        self._rewrite_button.setText(tr("article_detail.action_rewrite"))
        if self._item is not None:
            self._value_labels["status"].setText(article_status_label(self._item.status))
            self._value_labels["fact_check"].setText(_fact_check_label(self._item.fact_check_status))

    @staticmethod
    def _muted(text: str) -> QLabel:
        """Build a muted form label."""
        label = QLabel(text)
        label.setObjectName("Muted")
        return label

    def _make_action(
        self, text: str, signal: SignalInstance, *, primary: bool = False
    ) -> QPushButton:
        """Create an action button that emits ``signal`` with the article id.

        Args:
            text: Button caption.
            signal: The panel signal to emit on click.
            primary: Whether to style the button as the primary accent.

        Returns:
            The configured button.
        """
        button = QPushButton(text)
        if primary:
            button.setObjectName("Primary")
        button.clicked.connect(lambda: self._emit_for_current(signal))
        self._action_buttons.append(button)
        return button

    def _emit_for_current(self, signal: SignalInstance) -> None:
        """Emit ``signal`` with the current article id, if one is selected."""
        if self._item is not None:
            signal.emit(self._item.id)

    def _set_detail_visible(self, visible: bool) -> None:
        """Toggle between the metadata cards and the empty-state label."""
        self._empty_label.setVisible(not visible)
        self._meta_frame.setVisible(visible)
        self._actions_frame.setVisible(visible)

    def _set_actions_enabled(self, enabled: bool) -> None:
        """Enable or disable every action button."""
        for button in self._action_buttons:
            button.setEnabled(enabled)

    @property
    def current_item(self) -> ArticleFeedItem | None:
        """Return the currently displayed feed item, if any."""
        return self._item

    def clear(self) -> None:
        """Reset the panel to its empty state."""
        self._item = None
        self._set_detail_visible(False)
        self._set_actions_enabled(False)

    def set_item(self, item: ArticleFeedItem) -> None:
        """Populate the metadata from a feed item (without full content).

        Args:
            item: The selected article's feed projection.
        """
        self._item = item
        self._title_label.setText(item.title or tr("full_article.untitled"))
        labels = self._value_labels
        labels["source"].setText(_or_dash(item.source_name))
        labels["author"].setText(_or_dash(item.author))
        labels["published"].setText(_format_dt(item.published_at))
        labels["created"].setText(_format_dt(item.created_at))
        labels["category"].setText(_or_dash(category_display(item.category)))
        labels["status"].setText(article_status_label(item.status))
        labels["language"].setText(_or_dash(item.language.upper() if item.language else ""))
        labels["country"].setText(_or_dash(item.country))
        labels["word_count"].setText(str(item.word_count) if item.word_count else "—")
        labels["viral"].setText(
            "—" if item.viral_percent is None else f"{item.viral_percent}/100"
        )
        labels["fact_check"].setText(_fact_check_label(item.fact_check_status))
        labels["videos"].setText(_or_dash(""))
        labels["tags"].setText("—")
        self._set_url(item.url)
        self._rss_label.setText(_or_dash(item.rss_source))
        self._set_detail_visible(True)
        self._set_actions_enabled(True)

    def set_detail(self, detail: ArticleDetail) -> None:
        """Augment the panel with full-detail fields (tags/keywords).

        Args:
            detail: The full article detail projection.
        """
        if self._item is None or self._item.id != detail.item.id:
            self.set_item(detail.item)
        tag_text = ", ".join(detail.tags) if detail.tags else ""
        if not tag_text and detail.keywords:
            tag_text = ", ".join(detail.keywords)
        self._value_labels["tags"].setText(_or_dash(tag_text))
        self._value_labels["videos"].setText(_links_html(detail.video_urls) or _or_dash(""))
        if detail.item.word_count:
            self._value_labels["word_count"].setText(str(detail.item.word_count))

    def _set_url(self, url: str) -> None:
        """Render the original URL as a clickable link (or an em dash)."""
        if url:
            self._url_label.setText(f'<a href="{url}">{url}</a>')
        else:
            self._url_label.setText("—")
