"""Full article viewer panel (News Feed, Panel 3).

File: app/ui/widgets/article_viewer_panel.py
Purpose: Render the selected article inline in the feed: the title, a subtitle
    line (source · author · published), every extracted image shown as an inline
    gallery, and the full body content. Like the detail panel this is a pure
    view — it performs no I/O itself: images are decoded on a background worker
    and handed in one at a time via :meth:`add_image`. It emits
    :attr:`open_original_requested` / :attr:`view_full_requested` and the owning
    page wires them to services.
Author: NewsFlow AI Team — Ingestion stream
Date: 2026-05-31
"""

from __future__ import annotations

import base64
import html
import webbrowser
from contextlib import suppress
from datetime import datetime

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt, QUrl, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from app_newsflow_legacy.core.i18n import tr
from app_newsflow_legacy.services.news_feed_service import ArticleDetail, ArticleFeedItem

__all__ = ["ArticleViewerPanel"]

# Display width (px) for inline gallery images in the panel body.
_INLINE_IMAGE_WIDTH = 360


def _format_dt(value: datetime | None) -> str:
    """Render a timestamp as ``YYYY-MM-DD HH:MM`` (empty when None)."""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    return ""


def _pixmap_to_data_uri(pixmap: QPixmap, width: int) -> str:
    """Encode a pixmap as a base64 PNG ``data:`` URI for inline HTML embedding.

    Embedding the decoded image bytes directly (rather than referencing a remote
    URL or a document resource) guarantees the image renders: it removes any
    dependence on URL-matching between the ``<img src>`` and the resource added
    to the document, which is what caused blank/white image boxes.

    Args:
        pixmap: The decoded image.
        width: Max display width; the image is scaled down if wider.

    Returns:
        A ``data:image/png;base64,...`` URI string.
    """
    scaled = pixmap
    if pixmap.width() > width:
        scaled = pixmap.scaledToWidth(width, Qt.TransformationMode.SmoothTransformation)
    buffer_bytes = QByteArray()
    buffer = QBuffer(buffer_bytes)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    scaled.save(buffer, "PNG")
    buffer.close()
    b64 = base64.b64encode(bytes(buffer_bytes)).decode("ascii")
    return f"data:image/png;base64,{b64}"


def _image_html(url: str, pixmap: QPixmap, width: int = _INLINE_IMAGE_WIDTH) -> str:
    """Render a decoded image inline with a clickable source link below it.

    The image is embedded as a base64 ``data:`` URI so it always renders. The
    link below shows the decoded (``&amp;`` -> ``&``) source URL.

    Args:
        url: The image source URL (used only for the link below the image).
        pixmap: The decoded image, embedded inline as base64.
        width: Display width in pixels for the inline image.

    Returns:
        An HTML fragment showing the image followed by its source URL as a small
        clickable link.
    """
    data_uri = _pixmap_to_data_uri(pixmap, width)
    clean_url = html.unescape(url)
    safe_link = html.escape(clean_url, quote=True)
    return (
        f"<p><img src='{data_uri}' width='{width}'/><br/>"
        f"<a href='{safe_link}' style='font-size:8pt; color:#5b9bd5;'>{safe_link}</a></p>"
    )


def _content_to_html(content: str) -> str:
    """Convert plain/loose article text into safe paragraph HTML.

    Splits the text on blank lines into paragraphs and HTML-escapes each so that
    extracted content containing stray markup renders as text rather than being
    interpreted, then wraps each block in a ``<p>`` for readable spacing.

    Args:
        content: The article body (may contain newlines).

    Returns:
        An HTML fragment of escaped paragraphs.
    """
    blocks = [block.strip() for block in content.split("\n\n") if block.strip()]
    if not blocks:
        return ""
    paragraphs = []
    for block in blocks:
        escaped = html.escape(block).replace("\n", "<br/>")
        paragraphs.append(f"<p>{escaped}</p>")
    return "".join(paragraphs)


class ArticleViewerPanel(QWidget):
    """Read-only viewer for the full content and image gallery of an article.

    Renders an empty-state message until :meth:`set_detail` (or :meth:`set_item`)
    is called. Images are applied separately via :meth:`add_image` once decoded
    on a background worker, so the panel never performs I/O itself; an image that
    has not arrived yet simply does not appear (graceful degradation).
    """

    #: Emitted with the article id when "Open Original Article" is clicked.
    open_original_requested = Signal(int)
    #: Emitted with the article id when the View Full button is clicked.
    view_full_requested = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        """Initialize the (empty) viewer panel.

        Args:
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self._item: ArticleFeedItem | None = None
        self._content: str = ""
        self._image_urls: list[str] = []
        self._content_blocks: list[dict[str, str]] = []
        self._pixmaps: dict[str, QPixmap] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        """Construct the static widget tree."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        header = QHBoxLayout()
        self._heading = QLabel(tr("article_viewer.title"))
        self._heading.setObjectName("PageTitle")
        header.addWidget(self._heading)
        header.addStretch(1)
        self._view_full_button = QPushButton(tr("article_viewer.view_full"))
        self._view_full_button.setObjectName("Ghost")
        self._view_full_button.clicked.connect(self._emit_view_full)
        self._view_full_button.setEnabled(False)
        header.addWidget(self._view_full_button)
        self._open_button = QPushButton(tr("article_viewer.open_original"))
        self._open_button.setObjectName("Primary")
        self._open_button.clicked.connect(self._emit_open_original)
        self._open_button.setEnabled(False)
        header.addWidget(self._open_button)
        layout.addLayout(header)

        self._empty_label = QLabel(tr("article_viewer.empty"))
        self._empty_label.setObjectName("Muted")
        self._empty_label.setWordWrap(True)
        layout.addWidget(self._empty_label)

        self._title_label = QLabel("")
        self._title_label.setWordWrap(True)
        self._title_label.setTextInteractionFlags(
            self._title_label.textInteractionFlags()
        )
        title_font = self._title_label.font()
        title_font.setBold(True)
        title_font.setPointSize(title_font.pointSize() + 5)
        self._title_label.setFont(title_font)
        self._title_label.setVisible(False)
        layout.addWidget(self._title_label)

        self._subtitle_label = QLabel("")
        self._subtitle_label.setObjectName("Muted")
        self._subtitle_label.setWordWrap(True)
        self._subtitle_label.setVisible(False)
        layout.addWidget(self._subtitle_label)

        # The body holds the inline image gallery + full content as rich text.
        self._content_view = QTextBrowser()
        # Handle anchor clicks ourselves so the image-source link opens with a
        # decoded URL (&amp; -> &); otherwise the escaped "&amp;" breaks the CDN
        # signature param and yields a 401.
        self._content_view.setOpenExternalLinks(False)
        self._content_view.setOpenLinks(False)
        self._content_view.anchorClicked.connect(self._on_anchor_clicked)
        self._content_view.setFrameShape(QTextBrowser.Shape.NoFrame)
        self._content_view.setVisible(False)
        layout.addWidget(self._content_view, 1)

    def _emit_open_original(self) -> None:
        """Emit :attr:`open_original_requested` for the current article."""
        if self._item is not None:
            self.open_original_requested.emit(self._item.id)

    def _emit_view_full(self) -> None:
        """Emit :attr:`view_full_requested` for the current article."""
        if self._item is not None:
            self.view_full_requested.emit(self._item.id)

    def _on_anchor_clicked(self, url: QUrl) -> None:
        """Open a clicked link in the system browser with a decoded URL.

        Args:
            url: The clicked anchor's target URL.
        """
        # QUrl may still contain HTML entities like &amp; — decode them
        raw = url.toString()
        if not raw:
            return
        # Decode HTML entities: &amp; -> &
        target = html.unescape(raw)
        with suppress(Exception):  # pragma: no cover - platform dependent
            webbrowser.open(target)

    @property
    def current_item(self) -> ArticleFeedItem | None:
        """Return the currently displayed feed item, if any."""
        return self._item

    @property
    def image_urls(self) -> list[str]:
        """Return the ordered image URLs the panel expects to display."""
        return list(self._image_urls)

    def clear(self) -> None:
        """Reset the viewer to its empty state."""
        self._item = None
        self._content = ""
        self._image_urls = []
        self._content_blocks = []
        self._pixmaps = {}
        self._content_view.clear()
        self._content_view.setVisible(False)
        self._title_label.clear()
        self._title_label.setVisible(False)
        self._subtitle_label.clear()
        self._subtitle_label.setVisible(False)
        self._empty_label.setVisible(True)
        self._open_button.setEnabled(False)
        self._view_full_button.setEnabled(False)

    def retranslate_ui(self) -> None:
        """Refresh static labels for the active UI language."""
        self._heading.setText(tr("article_viewer.title"))
        self._view_full_button.setText(tr("article_viewer.view_full"))
        self._open_button.setText(tr("article_viewer.open_original"))
        self._empty_label.setText(tr("article_viewer.empty"))
        if self._item is not None and not self._item.title:
            self._title_label.setText(tr("full_article.untitled"))

    def set_detail(self, detail: ArticleDetail) -> None:
        """Render the full article (content + image gallery) from a detail.

        Args:
            detail: The full article detail (item + content + images).
        """
        self._content_blocks = list(detail.content_blocks)
        self._show(detail.item, detail.content, list(detail.images))

    def set_item(self, item: ArticleFeedItem) -> None:
        """Render a lightweight preview from a feed item (summary as content).

        Used for an immediate preview before the full detail finishes loading.
        Any lead thumbnail is shown as the sole gallery image until the full
        detail (and its images) arrive.

        Args:
            item: The selected article's feed projection.
        """
        self._content_blocks = []
        images = [item.thumbnail] if item.thumbnail else []
        self._show(item, item.summary, images)

    def _show(self, item: ArticleFeedItem, content: str, images: list[str]) -> None:
        """Populate the panel from an item, body text, and image URLs."""
        self._item = item
        self._content = content
        # Collect image URLs from content_blocks if available, merged with the
        # flat images list so all are fetched for display.
        if self._content_blocks:
            block_urls = [
                b["url"] for b in self._content_blocks
                if b.get("type") == "image" and b.get("url")
            ]
            # Merge: block URLs first (positioned), then any extras from images.
            seen = set(block_urls)
            merged = list(block_urls)
            for u in images:
                if u not in seen:
                    seen.add(u)
                    merged.append(u)
            self._image_urls = merged
        else:
            self._image_urls = images
        # Preserve any pixmaps already decoded for URLs that remain present.
        self._pixmaps = {u: p for u, p in self._pixmaps.items() if u in self._image_urls}
        self._title_label.setText(item.title or tr("full_article.untitled"))
        self._title_label.setVisible(True)
        self._subtitle_label.setText(self._subtitle_text(item))
        self._subtitle_label.setVisible(True)
        self._empty_label.setVisible(False)
        self._content_view.setVisible(True)
        self._open_button.setEnabled(bool(item.url))
        self._view_full_button.setEnabled(True)
        self._render()

    def add_image(self, url: str, pixmap: QPixmap) -> None:
        """Attach a decoded image and re-render so it appears inline.

        Args:
            url: The image URL (must be one of :attr:`image_urls`).
            pixmap: The decoded image; ignored when null or unknown.
        """
        if pixmap.isNull() or url not in self._image_urls:
            return
        # Store the decoded pixmap; it is embedded inline as base64 at render
        # time, so no document resource registration is needed.
        self._pixmaps[url] = pixmap
        self._render()

    def set_image(self, article_id: int, pixmap: QPixmap) -> None:
        """Apply a decoded lead image for the given article, if it is current.

        Back-compat shim retained for callers that fetch only the lead image:
        the lead image is the first entry in :attr:`image_urls`.

        Args:
            article_id: The article the image belongs to.
            pixmap: The decoded image pixmap.
        """
        if self._item is None or self._item.id != article_id or pixmap.isNull():
            return
        if self._image_urls:
            self.add_image(self._image_urls[0], pixmap)

    def _render(self) -> None:
        """Rebuild the body document from the content and any decoded images.

        When content_blocks are available, images are rendered at their correct
        positions within the article body. Otherwise falls back to legacy
        rendering (all images above the body text).
        """
        sections: list[str] = []

        if self._content_blocks:
            # Render with images at their correct document positions.
            for block in self._content_blocks:
                btype = block.get("type", "")
                if btype == "text":
                    value = block.get("value", "").strip()
                    if value:
                        escaped = html.escape(value).replace("\n", "<br/>")
                        sections.append(f"<p>{escaped}</p>")
                elif btype == "image":
                    url = block.get("url", "").strip()
                    pixmap = self._pixmaps.get(url)
                    if url and pixmap is not None:
                        sections.append(_image_html(url, pixmap))
        else:
            # Legacy fallback: all images above the body text.
            for url in self._image_urls:
                pixmap = self._pixmaps.get(url)
                if pixmap is not None:
                    sections.append(_image_html(url, pixmap))
            body = _content_to_html(self._content)
            if body:
                sections.append(body)

        self._content_view.setHtml("<div>" + "".join(sections) + "</div>")

    @staticmethod
    def _subtitle_text(item: ArticleFeedItem) -> str:
        """Build the ``source · author · published`` subtitle line."""
        parts: list[str] = []
        if item.source_name:
            parts.append(item.source_name)
        if item.author:
            parts.append(item.author)
        published = _format_dt(item.published_at)
        if published:
            parts.append(published)
        return "  ·  ".join(parts)
