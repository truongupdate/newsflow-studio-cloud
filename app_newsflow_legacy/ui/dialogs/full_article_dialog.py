"""Full article reader dialog (News Feed).

File: app/ui/dialogs/full_article_dialog.py
Purpose: Present the *entire* article in one focused, scrollable window: the
    title, a ``source · author · published`` subtitle, every extracted image
    rendered inline, and the full body content. It complements the slim Panel 3
    viewer in the News Feed by giving the operator a large, distraction-free
    reading surface (opened by the panel's "View Full" button).
Design:
    The dialog is a pure view built on :class:`QTextBrowser`. The body is laid
    out as an HTML document; images are referenced by URL and supplied to the
    document on demand via :meth:`add_image`, which the owning page calls once
    each image has been decoded on a background worker (the dialog itself never
    performs I/O, mirroring :class:`ArticleViewerPanel`). Until an image arrives
    its slot shows nothing, so a failed/slow download degrades gracefully.
Author: NewsFlow AI Team — Ingestion stream
Date: 2026-06-01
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
    QDialog,
    QHBoxLayout,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from app_newsflow_legacy.core.i18n import tr
from app_newsflow_legacy.services.news_feed_service import ArticleDetail, ArticleFeedItem

__all__ = ["FullArticleDialog"]


def _format_dt(value: datetime | None) -> str:
    """Render a timestamp as ``YYYY-MM-DD HH:MM`` (empty when None)."""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    return ""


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


def _content_to_html(content: str) -> str:
    """Convert loose article text into safe paragraph HTML.

    Splits the text on blank lines into paragraphs and HTML-escapes each so any
    stray markup renders as text rather than being interpreted.

    Args:
        content: The article body (may contain newlines).

    Returns:
        An HTML fragment of escaped paragraphs (empty string for empty input).
    """
    blocks = [block.strip() for block in content.split("\n\n") if block.strip()]
    paragraphs = []
    for block in blocks:
        escaped = html.escape(block).replace("\n", "<br/>")
        paragraphs.append(f"<p>{escaped}</p>")
    return "".join(paragraphs)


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


def _image_html(url: str, pixmap: QPixmap, width: int = 680) -> str:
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

def _video_links_html(video_urls: list[str]) -> str:
    """Render crawled video URLs as clickable links."""
    links: list[str] = []
    for url in video_urls:
        value = url.strip()
        if not value:
            continue
        safe = html.escape(value, quote=True)
        links.append(f"<li><a href='{safe}'>{safe}</a></li>")
    if not links:
        return ""
    title = html.escape(tr("full_article.video_links"))
    return f"<h2>{title}</h2><ul>{''.join(links)}</ul>"


def _content_blocks_to_html(
    blocks: list[dict[str, str]], pixmaps: dict[str, QPixmap]
) -> str:
    """Render content blocks into HTML with images at their correct positions.

    Args:
        blocks: Ordered content blocks from extraction (text + image interleaved).
        pixmaps: Decoded image pixmaps keyed by source URL. Only images that
            have been decoded are rendered inline (embedded as base64).

    Returns:
        An HTML fragment with paragraphs and images in document order. Each image
        is followed by its source URL as a clickable link.
    """
    sections: list[str] = []
    for block in blocks:
        btype = block.get("type", "")
        if btype == "text":
            value = block.get("value", "").strip()
            if value:
                escaped = html.escape(value).replace("\n", "<br/>")
                sections.append(f"<p>{escaped}</p>")
        elif btype == "image":
            url = block.get("url", "").strip()
            pixmap = pixmaps.get(url)
            if url and pixmap is not None:
                sections.append(_image_html(url, pixmap))
    return "".join(sections)


class FullArticleDialog(QDialog):
    """Modeless reader showing the full article content and every image.

    The dialog renders immediately from an :class:`ArticleDetail` and then
    accepts decoded images one at a time via :meth:`add_image`. Images are
    placed inline (in their stored order) above the body text.
    """

    #: Emitted with the article id when "Open Original Article" is clicked.
    open_original_requested = Signal(int)

    def __init__(self, detail: ArticleDetail, parent: QWidget | None = None) -> None:
        """Initialize and render the dialog for a loaded article detail.

        Args:
            detail: The full article projection (item + content + images).
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self._detail = detail
        self._item = detail.item
        self._content_blocks = list(detail.content_blocks)
        # Collect image URLs from content_blocks (positioned) + detail.images (fallback).
        block_image_urls = [
            b["url"] for b in self._content_blocks
            if b.get("type") == "image" and b.get("url")
        ]
        # Use block images if available; otherwise fall back to the flat list.
        self._image_urls = block_image_urls if block_image_urls else list(detail.images)
        # Decoded pixmaps keyed by their source URL, applied as document resources.
        self._pixmaps: dict[str, QPixmap] = {}
        self.setObjectName("FullArticleDialog")
        self.setModal(False)
        self.setMinimumSize(720, 640)
        self.setWindowTitle(self._item.title or tr("full_article.title"))
        self._build_ui()
        self._render()

    @property
    def image_urls(self) -> list[str]:
        """Return the ordered image URLs the dialog expects to display."""
        return list(self._image_urls)

    @property
    def current_article_id(self) -> int:
        """Return the id of the article this dialog is displaying."""
        return self._item.id

    def _build_ui(self) -> None:
        """Construct the static widget tree."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        self._browser = QTextBrowser()
        self._browser.setObjectName("FullArticleBody")
        # We handle anchor clicks ourselves (via anchorClicked) so the link URL
        # is decoded from HTML entities (&amp; -> &) before opening; letting Qt
        # open it directly would pass the escaped "&amp;" through and break the
        # CDN signature param, causing a 401.
        self._browser.setOpenExternalLinks(False)
        self._browser.setOpenLinks(False)
        self._browser.anchorClicked.connect(self._on_anchor_clicked)
        self._browser.setFrameShape(QTextBrowser.Shape.NoFrame)
        layout.addWidget(self._browser, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        self._open_button = QPushButton(tr("article_viewer.open_original"))
        self._open_button.setObjectName("Primary")
        self._open_button.clicked.connect(self._emit_open_original)
        self._open_button.setEnabled(bool(self._item.url))
        footer.addWidget(self._open_button)

        self._close_button = QPushButton(tr("common.close"))
        self._close_button.setObjectName("Ghost")
        self._close_button.clicked.connect(self.close)
        footer.addWidget(self._close_button)
        layout.addLayout(footer)

    def _emit_open_original(self) -> None:
        """Emit :attr:`open_original_requested` for the current article."""
        self.open_original_requested.emit(self._item.id)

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

    def add_image(self, url: str, pixmap: QPixmap) -> None:
        """Attach a decoded image and re-render so it appears inline.

        Args:
            url: The image URL (must match one of :attr:`image_urls`).
            pixmap: The decoded image; ignored when null or unknown.
        """
        if pixmap.isNull() or url not in self._image_urls:
            return
        # Store the decoded pixmap; it is embedded inline as base64 at render
        # time, so no document resource registration is needed.
        self._pixmaps[url] = pixmap
        self._render()

    def _render(self) -> None:
        """Rebuild the document HTML from the detail and any decoded images.

        When content_blocks are available (from trafilatura XML extraction),
        images are rendered at their correct positions within the article body.
        Otherwise falls back to legacy rendering (all images above the body).
        """
        item = self._item
        title = html.escape(item.title or tr("full_article.untitled"))
        subtitle = html.escape(_subtitle_text(item))

        sections: list[str] = [f"<h1>{title}</h1>"]
        if subtitle:
            sections.append(f"<p class='subtitle'><i>{subtitle}</i></p>")
        video_links = _video_links_html(self._detail.video_urls)
        if video_links:
            sections.append(video_links)

        if self._content_blocks:
            # Render with images at their correct document positions.
            body = _content_blocks_to_html(self._content_blocks, self._pixmaps)
            sections.append(body or f"<p><i>{tr('full_article.no_content')}</i></p>")
        else:
            # Legacy fallback: all images above the body text.
            for url in self._image_urls:
                pixmap = self._pixmaps.get(url)
                if pixmap is not None:
                    sections.append(_image_html(url, pixmap))

            body = _content_to_html(self._detail.content)
            sections.append(body or f"<p><i>{tr('full_article.no_content')}</i></p>")

        self._browser.setHtml(
            "<div style='font-size:11pt;'>" + "".join(sections) + "</div>"
        )
