"""AI Content Studio page.

File: app/ui/pages/ai_content_studio.py
Purpose: A dedicated workspace where the operator turns a source news article
    into an AI-rewritten short-form video script. Reaching this page is the
    target of the News Feed "Rewrite" action: the selected article is loaded
    here, the operator picks a target length (15s / 30s / 60s), and
    :class:`~app.services.script_service.ScriptService` generates rewritten
    script variants (hook + body + ending, plus title, caption, hashtags) on a
    background worker so the UI never blocks. From here the prepared content can
    be handed off to the Video Studio.

Design:
    The page owns no data access. It depends on an injected
    :class:`ScriptService` (attached after construction via :meth:`set_service`)
    and stays inert/disabled until both a service and a source article are
    present. Generation runs on a :class:`CallableWorker` (its own event loop in
    a worker thread) following the same pattern as the other pages.
Author: NewsFlow AI Team — Content Generation stream
Date: 2026-06-01
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QWidget,
)

from app_newsflow_legacy.core.constants import (
    IMAGE_SOURCE_STOCK_ONLY,
    ScriptDuration,
)
from app_newsflow_legacy.core.i18n import tr
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.content_studio_service import ContentStudioService
from app_newsflow_legacy.services.news_feed_service import ArticleDetail, NewsFeedService
from app_newsflow_legacy.services.script_service import ScriptResult, ScriptService
from app_newsflow_legacy.services.visual_service import ArticleVisuals, SelectedVisual, VisualService
from app_newsflow_legacy.ui.pages.base_page import BasePage

logger = get_logger(__name__)

# Default render template used for drafts created from the AI Content Studio.
_DEFAULT_TEMPLATE = "tiktok_news"

__all__ = ["DURATION_OPTIONS", "AIContentStudioPage"]

# Selectable script lengths offered in the UI, in display order. The label is
# resolved through tr() at build/retranslate time using the duration's i18n key.
DURATION_OPTIONS: tuple[tuple[ScriptDuration, str], ...] = (
    (ScriptDuration.SHORT_15, "ai_studio.duration_15"),
    (ScriptDuration.MEDIUM_30, "ai_studio.duration_30"),
    (ScriptDuration.LONG_60, "ai_studio.duration_60"),
)

# Default length pre-selected when the page opens (30s, per product direction).
_DEFAULT_DURATION = ScriptDuration.MEDIUM_30

# Number of distinct A/B variants requested per generation (Req 8.3).
_VARIANT_COUNT = 3

# Thumbnail size (px) for gathered visuals shown in the studio's image strip.
_THUMB_PX = 96


@dataclass(frozen=True)
class _ArticleInput:
    """Minimal article shape satisfying ``ScriptService``'s ``ArticleLike`` port.

    Built from an :class:`ArticleDetail` so the service can rewrite the source
    without depending on the ORM or the feed DTOs directly.

    Attributes:
        id: The source article id (recorded with persisted scripts).
        title: The article headline.
        content: The cleaned article body text.
        language: Detected source language code, or None.
        category: The article category value (used to gather visuals).
        keywords: Salient keywords (used to gather visuals).
        images: Article image URLs in priority order.
    """

    id: int
    title: str
    content: str
    language: str | None
    category: str = ""
    keywords: list[str] = field(default_factory=list)
    images: list[str] = field(default_factory=list)


class AIContentStudioPage(BasePage):
    """Rewrite a source article into AI short-form video script variants.

    Constructed serviceless (placeholder-friendly for tests/early bring-up): the
    Generate action stays disabled until :meth:`set_service` attaches a
    :class:`ScriptService` and :meth:`load_article` provides a source article.
    """

    #: Emitted with a status message suitable for a toast.
    status_message = Signal(str)
    #: Emitted with an error message suitable for an error toast.
    error_message = Signal(str)
    #: Emitted with the source article id when "Send to Video Studio" is used
    #: but no draft could be created (navigation-only fallback).
    send_to_video_requested = Signal(int)
    #: Emitted with the created draft video's id when a draft is persisted.
    draft_created = Signal(int)

    def __init__(
        self,
        *,
        script_service: ScriptService | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """Initialize the AI Content Studio page.

        Args:
            script_service: Service that generates rewritten script variants;
                optional (attached later via :meth:`set_service`).
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self._service = script_service
        self._feed: NewsFeedService | None = None
        self._visuals_service: VisualService | None = None
        self._content_service: ContentStudioService | None = None
        self._image_source: str = "article_then_stock"
        self._auto_generate: bool = False
        self._article: _ArticleInput | None = None
        self._variants: list[ScriptResult] = []
        self._selected_visuals: list[SelectedVisual] = []
        self._workers: list[Any] = []
        self._build_ui()
        self._set_generate_enabled(False)
        self._set_handoff_enabled(False)

    # --- Construction --------------------------------------------------------

    def _build_ui(self) -> None:
        """Construct the static widget tree."""
        self._heading = QLabel(tr("ai_studio.title"))
        heading_font = self._heading.font()
        heading_font.setPointSize(heading_font.pointSize() + 4)
        heading_font.setBold(True)
        self._heading.setFont(heading_font)
        self.content_layout.addWidget(self._heading)

        self._subtitle = QLabel(tr("ai_studio.subtitle"))
        self._subtitle.setObjectName("Muted")
        self._subtitle.setWordWrap(True)
        self.content_layout.addWidget(self._subtitle)

        self._build_source_section()
        self._build_controls()
        self._build_result_section()
        self._build_images_section()
        self.content_layout.addStretch(1)

    def _build_source_section(self) -> None:
        """Build the (read-only) source article title + content view."""
        self._lbl_source = QLabel(tr("ai_studio.source_article"))
        self._lbl_source.setObjectName("GroupLabel")
        self.content_layout.addWidget(self._lbl_source)

        self.source_title = QLabel(tr("ai_studio.no_article"))
        self.source_title.setWordWrap(True)
        title_font = self.source_title.font()
        title_font.setBold(True)
        self.source_title.setFont(title_font)
        self.content_layout.addWidget(self.source_title)

        self.source_content = QPlainTextEdit()
        self.source_content.setReadOnly(True)
        self.source_content.setObjectName("SourceContent")
        self.source_content.setPlaceholderText(tr("ai_studio.no_article_hint"))
        self.source_content.setMaximumHeight(160)
        self.content_layout.addWidget(self.source_content)

    def _build_controls(self) -> None:
        """Build the duration selector + Generate action row."""
        row = QHBoxLayout()
        self._lbl_duration = QLabel(tr("ai_studio.duration"))
        row.addWidget(self._lbl_duration)

        self.duration_combo = QComboBox()
        for duration, label_key in DURATION_OPTIONS:
            self.duration_combo.addItem(tr(label_key), duration)
        self._select_default_duration()
        row.addWidget(self.duration_combo)
        row.addStretch(1)

        self.generate_button = QPushButton(tr("ai_studio.generate"))
        self.generate_button.setObjectName("Primary")
        self.generate_button.clicked.connect(self.generate)
        row.addWidget(self.generate_button)
        self.content_layout.addLayout(row)

        self.progress_label = QLabel("")
        self.progress_label.setObjectName("Muted")
        self.content_layout.addWidget(self.progress_label)

    def _build_result_section(self) -> None:
        """Build the generated-variant selector and editable result fields."""
        self._lbl_result = QLabel(tr("ai_studio.result"))
        self._lbl_result.setObjectName("GroupLabel")
        self.content_layout.addWidget(self._lbl_result)

        variant_row = QHBoxLayout()
        self._lbl_variant = QLabel(tr("ai_studio.variant"))
        variant_row.addWidget(self._lbl_variant)
        self.variant_combo = QComboBox()
        self.variant_combo.currentIndexChanged.connect(self._on_variant_changed)
        variant_row.addWidget(self.variant_combo)
        variant_row.addStretch(1)
        self.content_layout.addLayout(variant_row)

        self.result_title = QLabel("")
        self.result_title.setWordWrap(True)
        self.content_layout.addWidget(self.result_title)

        self.result_script = QPlainTextEdit()
        self.result_script.setPlaceholderText(tr("ai_studio.result_placeholder"))
        self.content_layout.addWidget(self.result_script, 1)

        self.result_caption = QPlainTextEdit()
        self.result_caption.setPlaceholderText(tr("ai_studio.caption_placeholder"))
        self.result_caption.setMaximumHeight(70)
        self.content_layout.addWidget(self.result_caption)

        self.result_hashtags = QLabel("")
        self.result_hashtags.setObjectName("Muted")
        self.result_hashtags.setWordWrap(True)
        self.content_layout.addWidget(self.result_hashtags)

        self.result_quality = QLabel("")
        self.result_quality.setObjectName("QualityScore")
        self.content_layout.addWidget(self.result_quality)

        self.send_button = QPushButton(tr("ai_studio.send_to_video"))
        self.send_button.clicked.connect(self._emit_send_to_video)
        self.content_layout.addWidget(self.send_button)

    def _build_images_section(self) -> None:
        """Build the visual-gathering controls and the thumbnail strip."""
        row = QHBoxLayout()
        self._lbl_images = QLabel(tr("ai_studio.images"))
        self._lbl_images.setObjectName("GroupLabel")
        row.addWidget(self._lbl_images)
        row.addStretch(1)
        self.gather_button = QPushButton(tr("ai_studio.gather_images"))
        self.gather_button.clicked.connect(self.gather_images)
        row.addWidget(self.gather_button)
        self.content_layout.addLayout(row)

        self.images_status = QLabel(tr("ai_studio.no_images"))
        self.images_status.setObjectName("Muted")
        self.images_status.setWordWrap(True)
        self.content_layout.addWidget(self.images_status)

        self._images_scroll = QScrollArea()
        self._images_scroll.setWidgetResizable(True)
        self._images_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self._images_scroll.setFixedHeight(_THUMB_PX + 28)
        self._images_host = QWidget()
        self._images_layout = QHBoxLayout(self._images_host)
        self._images_layout.setContentsMargins(0, 0, 0, 0)
        self._images_layout.setSpacing(8)
        self._images_layout.addStretch(1)
        self._images_scroll.setWidget(self._images_host)
        self.content_layout.addWidget(self._images_scroll)
        self.gather_button.setEnabled(False)

    # --- Enablement ----------------------------------------------------------

    def _set_generate_enabled(self, enabled: bool) -> None:
        """Enable or disable the Generate action and duration selector."""
        self.generate_button.setEnabled(enabled)
        self.duration_combo.setEnabled(enabled)

    def _set_handoff_enabled(self, enabled: bool) -> None:
        """Enable or disable the variant selector and Video Studio handoff."""
        self.variant_combo.setEnabled(enabled)
        self.send_button.setEnabled(enabled)

    def _refresh_generate_enabled(self) -> None:
        """Generate is available only with both a service and a source article."""
        self._set_generate_enabled(
            self._service is not None and self._article is not None
        )

    def set_service(self, script_service: ScriptService) -> None:
        """Attach the script service after construction.

        Args:
            script_service: The service used to generate rewritten scripts.
        """
        self._service = script_service
        self._refresh_generate_enabled()

    def set_feed_service(self, feed_service: NewsFeedService) -> None:
        """Attach the feed service used to load a source article by id.

        Args:
            feed_service: Read service that resolves an article's full detail.
        """
        self._feed = feed_service

    def set_visual_service(self, visual_service: VisualService) -> None:
        """Attach the visual service used to gather images for the article.

        Args:
            visual_service: Service that selects article images + stock fallback.
        """
        self._visuals_service = visual_service
        self._refresh_gather_enabled()

    def set_content_service(self, content_service: ContentStudioService) -> None:
        """Attach the content service used to persist a draft video.

        When present, "Send to Video Studio" creates a real draft video linking
        the article, the selected script variant, and the chosen template;
        otherwise the action falls back to navigation only.

        Args:
            content_service: The Content Studio service.
        """
        self._content_service = content_service

    def set_image_source(self, image_source: str) -> None:
        """Set the image-source strategy (from the Auto Content settings).

        Args:
            image_source: One of the ``IMAGE_SOURCE_*`` strategy values.
        """
        self._image_source = image_source

    def set_auto_generate(self, enabled: bool) -> None:
        """Enable/disable auto-generating a script when an article is loaded.

        When enabled, routing a Rewrite action here (or otherwise loading an
        article) immediately kicks off generation, so the operator lands on
        ready-made variants without a second click.

        Args:
            enabled: Whether to auto-generate on load.
        """
        self._auto_generate = enabled

    def set_default_duration(self, duration: str) -> None:
        """Pre-select a default script duration from the Auto Content settings.

        Args:
            duration: A :class:`ScriptDuration` value (e.g. ``"medium_30"``).
                Unknown values leave the current selection unchanged.
        """
        try:
            target = ScriptDuration(duration)
        except ValueError:
            return
        for index in range(self.duration_combo.count()):
            if self.duration_combo.itemData(index) == target:
                self.duration_combo.setCurrentIndex(index)
                return

    def _refresh_gather_enabled(self) -> None:
        """Gather is available only with both a visual service and an article."""
        self.gather_button.setEnabled(
            self._visuals_service is not None and self._article is not None
        )

    # --- Source article loading ----------------------------------------------

    def load_article_by_id(self, article_id: int) -> None:
        """Load a source article by id via the feed service (Rewrite target).

        Fetches the full :class:`ArticleDetail` on a background worker, then
        loads it into the studio. Used when the News Feed routes a Rewrite action
        here carrying only the article id.

        Args:
            article_id: The article to load and rewrite.
        """
        if self._feed is None:
            self._emit_error(tr("ai_studio.generate_unavailable"))
            return
        feed = self._feed
        self.progress_label.setText(tr("ai_studio.loading_article"))
        worker = self._spawn(lambda: feed.get_detail(article_id))
        worker.finished_ok.connect(self._apply_loaded_article)
        worker.error.connect(self._emit_error)
        worker.start()

    def _apply_loaded_article(self, detail: object) -> None:
        """Load a fetched article detail into the studio, if valid."""
        if isinstance(detail, ArticleDetail):
            self.load_article(detail)
        else:
            self.progress_label.setText("")
            self._emit_error(tr("ai_studio.article_load_failed"))

    def load_article(self, detail: ArticleDetail) -> None:
        """Load a source article into the studio (target of the Rewrite action).

        Args:
            detail: The full article detail to rewrite.
        """
        item = detail.item
        self._article = _ArticleInput(
            id=item.id,
            title=item.title,
            content=detail.content or item.summary,
            language=item.language or None,
            category=item.category,
            keywords=list(detail.keywords),
            images=list(detail.images),
        )
        self.source_title.setText(item.title or tr("ai_studio.untitled"))
        self.source_content.setPlainText(self._article.content)
        # A freshly loaded article clears any prior generation result + visuals.
        self._variants = []
        self._populate_variants()
        self._clear_visuals()
        self.progress_label.setText("")
        self._refresh_generate_enabled()
        self._refresh_gather_enabled()
        self.status_message.emit(tr("ai_studio.article_loaded", title=item.title))
        # Auto-generate immediately when enabled in Auto Content settings.
        if self._auto_generate and self._service is not None:
            self.generate()

    @property
    def current_article_id(self) -> int | None:
        """Return the id of the loaded source article, if any."""
        return self._article.id if self._article is not None else None

    # --- Generation ----------------------------------------------------------

    def selected_duration(self) -> ScriptDuration:
        """Return the currently selected target script duration.

        Qt may return the stored enum as its plain ``str`` value, so the value
        is coerced back to :class:`ScriptDuration` defensively.
        """
        data = self.duration_combo.currentData()
        if isinstance(data, ScriptDuration):
            return data
        try:
            return ScriptDuration(str(data))
        except ValueError:
            return _DEFAULT_DURATION

    def generate(self) -> None:
        """Generate rewritten script variants for the loaded article."""
        if self._service is None or self._article is None:
            self._emit_error(tr("ai_studio.generate_unavailable"))
            return
        article = self._article
        duration = self.selected_duration()
        service = self._service
        logger.info(
            "AI Studio: generating %d variant(s) for article_id=%s (duration=%s).",
            _VARIANT_COUNT,
            getattr(article, "id", "?"),
            duration,
        )
        self._set_generate_enabled(False)
        self.progress_label.setText(tr("ai_studio.generating"))

        worker = self._spawn(
            lambda: service.generate(article, duration, n=_VARIANT_COUNT)
        )
        worker.finished_ok.connect(self._apply_variants)
        worker.error.connect(self._on_generate_error)
        worker.start()

    def _apply_variants(self, variants: object) -> None:
        """Populate the result UI from generated variants.

        Args:
            variants: The list of :class:`ScriptResult` from the worker.
        """
        self._refresh_generate_enabled()
        typed = (
            [v for v in variants if isinstance(v, ScriptResult)]
            if isinstance(variants, list)
            else []
        )
        self._variants = typed
        self._populate_variants()
        if typed:
            logger.info("AI Studio: generated %d variant(s).", len(typed))
            self.progress_label.setText(
                tr("ai_studio.generated", count=len(typed))
            )
            self.status_message.emit(tr("ai_studio.generated", count=len(typed)))
        else:
            logger.warning("AI Studio: generation returned 0 variants.")
            self.progress_label.setText(tr("ai_studio.no_variants"))

    def _on_generate_error(self, message: str) -> None:
        """Re-enable Generate and surface a generation failure."""
        self._refresh_generate_enabled()
        self.progress_label.setText(tr("ai_studio.generate_failed"))
        self._emit_error(message)

    # --- Variant display ------------------------------------------------------

    def _populate_variants(self) -> None:
        """Rebuild the variant selector and show the first variant (if any)."""
        self.variant_combo.blockSignals(True)
        self.variant_combo.clear()
        for index, variant in enumerate(self._variants, start=1):
            self.variant_combo.addItem(
                tr(
                    "ai_studio.variant_n",
                    n=index,
                    words=variant.word_count,
                    score=variant.quality_score,
                )
            )
        self.variant_combo.blockSignals(False)
        if self._variants:
            self.variant_combo.setCurrentIndex(0)
            self._show_variant(0)
            self._set_handoff_enabled(True)
        else:
            self.result_title.setText("")
            self.result_script.setPlainText("")
            self.result_caption.setPlainText("")
            self.result_hashtags.setText("")
            self.result_quality.setText("")
            self._set_handoff_enabled(False)

    def _on_variant_changed(self, index: int) -> None:
        """Show the variant at ``index`` when the selector changes."""
        if 0 <= index < len(self._variants):
            self._show_variant(index)

    def _show_variant(self, index: int) -> None:
        """Render the selected variant into the editable result fields."""
        variant = self._variants[index]
        self.result_title.setText(variant.title)
        self.result_script.setPlainText(variant.narration)
        self.result_caption.setPlainText(variant.caption)
        self.result_hashtags.setText(" ".join(variant.hashtags))
        self._display_quality_score(variant.quality_score)

    def _display_quality_score(self, score: float) -> None:
        """Display quality score with color-coded styling.

        Args:
            score: Quality score between 0.0 and 10.0.
        """
        if score >= 8.0:
            color = "#4caf50"  # green
            label = tr("ai_studio.quality_excellent")
        elif score >= 6.0:
            color = "#ff9800"  # orange
            label = tr("ai_studio.quality_good")
        elif score >= 4.0:
            color = "#ffc107"  # amber
            label = tr("ai_studio.quality_fair")
        else:
            color = "#f44336"  # red
            label = tr("ai_studio.quality_low")
        self.result_quality.setText(
            f'<span style="color:{color}; font-weight:bold;">'
            f'★ {score}/10 - {label}</span>'
        )

    # --- Visuals (Phase D) ----------------------------------------------------

    def gather_images(self) -> None:
        """Gather visuals for the loaded article (article images + stock).

        Honors the configured image-source strategy: ``stock_only`` skips the
        article images so the service falls through to the stock background;
        otherwise the article's own images take priority (article-first), with
        stock as the guaranteed fallback (Req 10.1).
        """
        if self._visuals_service is None or self._article is None:
            self._emit_error(tr("ai_studio.images_unavailable"))
            return
        visuals = self._build_article_visuals()
        if visuals is None:
            self._emit_error(tr("ai_studio.images_unavailable"))
            return
        service = self._visuals_service
        self.gather_button.setEnabled(False)
        self.images_status.setText(tr("ai_studio.gathering_images"))
        worker = self._spawn(lambda: service.select(visuals))
        worker.finished_ok.connect(self._apply_visuals)
        worker.error.connect(self._on_gather_error)
        worker.start()

    def _build_article_visuals(self) -> ArticleVisuals | None:
        """Build the :class:`ArticleVisuals` input for the loaded article.

        Applies the image-source strategy: ``stock_only`` passes no article
        images (forcing the stock fallback); every other strategy passes the
        article's own images so they take priority.

        Returns:
            The visuals input, or None when no article is loaded.
        """
        if self._article is None:
            return None
        article = self._article
        image_urls = (
            [] if self._image_source == IMAGE_SOURCE_STOCK_ONLY else list(article.images)
        )
        return ArticleVisuals(
            article_id=article.id,
            title=article.title,
            category=article.category,
            keywords=article.keywords,
            image_urls=image_urls,
        )

    def _apply_visuals(self, visuals: object) -> None:
        """Render gathered visuals into the thumbnail strip.

        Args:
            visuals: The list of :class:`SelectedVisual` from the worker.
        """
        self._refresh_gather_enabled()
        selected = (
            [v for v in visuals if isinstance(v, SelectedVisual)]
            if isinstance(visuals, list)
            else []
        )
        self._selected_visuals = selected
        self._clear_visuals()
        if not selected:
            self.images_status.setText(tr("ai_studio.no_images"))
            return
        for visual in selected:
            self._add_visual_thumbnail(visual)
        article_count = sum(1 for v in selected if v.origin.value == "article")
        self.images_status.setText(
            tr(
                "ai_studio.images_gathered",
                count=len(selected),
                article=article_count,
            )
        )
        self.status_message.emit(
            tr("ai_studio.images_gathered", count=len(selected), article=article_count)
        )

    def _add_visual_thumbnail(self, visual: SelectedVisual) -> None:
        """Add a single visual to the strip, fetching its bytes on a worker."""
        label = QLabel()
        label.setFixedSize(_THUMB_PX, _THUMB_PX)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setObjectName("ThumbTile")
        label.setText(visual.origin.value)
        label.setToolTip(visual.url or visual.local_path or visual.origin.value)
        # Insert before the trailing stretch so tiles flow left-to-right.
        self._images_layout.insertWidget(self._images_layout.count() - 1, label)
        source = visual.url or visual.local_path
        if source:
            worker = self._spawn(lambda: _load_image_bytes(source))
            worker.finished_ok.connect(
                lambda data, lbl=label: self._apply_thumbnail(lbl, data)
            )
            worker.start()

    def _apply_thumbnail(self, label: QLabel, data: object) -> None:
        """Decode downloaded bytes into a scaled pixmap on a strip tile."""
        try:
            import shiboken6

            if not shiboken6.isValid(label):
                return
        except Exception:
            pass
        if not isinstance(data, bytes | bytearray) or not data:
            return
        pixmap = QPixmap()
        if pixmap.loadFromData(bytes(data)):
            label.setText("")
            label.setPixmap(
                pixmap.scaled(
                    _THUMB_PX,
                    _THUMB_PX,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )

    def _clear_visuals(self) -> None:
        """Remove all thumbnail tiles from the strip (keeping the stretch)."""
        while self._images_layout.count() > 1:
            item = self._images_layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.deleteLater()

    @property
    def selected_visuals(self) -> list[SelectedVisual]:
        """Return the visuals gathered for the loaded article."""
        return list(self._selected_visuals)

    def _on_gather_error(self, message: str) -> None:
        """Re-enable gathering and surface a visual-selection failure."""
        self._refresh_gather_enabled()
        self.images_status.setText(tr("ai_studio.gather_failed"))
        self._emit_error(message)

    # --- Handoff --------------------------------------------------------------

    def _emit_send_to_video(self) -> None:
        """Create a draft video (or navigate) when "Send to Video Studio" runs.

        When a content service and a generated/selected script variant are
        available, a draft video is persisted on a background worker linking the
        article, the selected script variant, the chosen template, and any
        gathered visuals; :attr:`draft_created` fires with the new video id on
        success. Otherwise the action falls back to navigation only via
        :attr:`send_to_video_requested`.
        """
        if self._article is None:
            self._emit_error(tr("ai_studio.generate_unavailable"))
            return
        variant = self._current_variant()
        if self._content_service is None or variant is None:
            # No draft can be built (no service or no script yet): navigate only.
            self.send_to_video_requested.emit(self._article.id)
            self.status_message.emit(tr("ai_studio.sent_to_video"))
            return

        service = self._content_service
        article_id = self._article.id
        version = variant.version
        visuals = list(self._selected_visuals) or None
        self.send_button.setEnabled(False)
        self.status_message.emit(tr("ai_studio.creating_draft"))
        worker = self._spawn(
            lambda: service.create_draft(
                article_id=article_id,
                script_version=version,
                template=_DEFAULT_TEMPLATE,
                visuals=visuals,
            )
        )
        worker.finished_ok.connect(self._on_draft_created)
        worker.error.connect(self._on_draft_error)
        worker.start()

    def _current_variant(self) -> ScriptResult | None:
        """Return the currently selected script variant, if any."""
        index = self.variant_combo.currentIndex()
        if 0 <= index < len(self._variants):
            return self._variants[index]
        return None

    def _on_draft_created(self, video_id: object) -> None:
        """Handle a successfully created draft video."""
        self.send_button.setEnabled(bool(self._variants))
        if isinstance(video_id, int) and video_id > 0:
            self.draft_created.emit(video_id)
            self.status_message.emit(tr("ai_studio.draft_created"))
        else:
            self.status_message.emit(tr("ai_studio.sent_to_video"))

    def _on_draft_error(self, message: str) -> None:
        """Re-enable the handoff and surface a draft-creation failure."""
        self.send_button.setEnabled(bool(self._variants))
        self._emit_error(message)

    # --- i18n -----------------------------------------------------------------

    def retranslate_ui(self) -> None:
        """Update all labels/placeholders/buttons in the active language."""
        self._heading.setText(tr("ai_studio.title"))
        self._subtitle.setText(tr("ai_studio.subtitle"))
        self._lbl_source.setText(tr("ai_studio.source_article"))
        self.source_content.setPlaceholderText(tr("ai_studio.no_article_hint"))
        self._lbl_duration.setText(tr("ai_studio.duration"))
        self.generate_button.setText(tr("ai_studio.generate"))
        self._lbl_result.setText(tr("ai_studio.result"))
        self._lbl_variant.setText(tr("ai_studio.variant"))
        self.result_script.setPlaceholderText(tr("ai_studio.result_placeholder"))
        self.result_caption.setPlaceholderText(tr("ai_studio.caption_placeholder"))
        self.send_button.setText(tr("ai_studio.send_to_video"))
        self._lbl_images.setText(tr("ai_studio.images"))
        self.gather_button.setText(tr("ai_studio.gather_images"))
        if not self._selected_visuals:
            self.images_status.setText(tr("ai_studio.no_images"))
        for i, (_duration, label_key) in enumerate(DURATION_OPTIONS):
            self.duration_combo.setItemText(i, tr(label_key))
        if self._article is None:
            self.source_title.setText(tr("ai_studio.no_article"))

    # --- Helpers --------------------------------------------------------------

    def _select_default_duration(self) -> None:
        """Pre-select the default target duration without firing signals."""
        index = self.duration_combo.findData(_DEFAULT_DURATION)
        if index >= 0:
            self.duration_combo.setCurrentIndex(index)

    def _emit_error(self, message: str) -> None:
        """Surface an error via the status and error signals."""
        self.status_message.emit(tr("common.error", message=message))
        self.error_message.emit(message)
        logger.warning("AI Content Studio error: %s", message)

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


    def _stop_workers(self) -> None:
        """Wait for thumbnail workers before the page is destroyed."""
        for worker in list(self._workers):
            try:
                if hasattr(worker, "isRunning") and worker.isRunning():
                    worker.quit()
                    worker.wait(20000)
            except RuntimeError:
                pass
        self._workers.clear()

    def closeEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        self._stop_workers()
        super().closeEvent(event)

async def _load_image_bytes(source: str) -> bytes | None:
    """Fetch image bytes from a remote URL or a local file path.

    Tolerates failures by returning None so a missing/broken visual simply
    leaves its placeholder tile rather than raising.

    Args:
        source: A remote ``http(s)`` URL or a local filesystem path.

    Returns:
        The raw image bytes, or None when the fetch fails or the source is empty.
    """
    if not source:
        return None
    if source.startswith(("http://", "https://")):
        try:
            import httpx

            async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
                response = await client.get(source)
                response.raise_for_status()
                return response.content
        except Exception as exc:  # pragma: no cover - network dependent
            logger.debug("Visual fetch failed for %s: %s", source, exc)
            return None
    try:
        from pathlib import Path

        path = Path(source)
        if path.is_file():
            return path.read_bytes()
    except OSError as exc:  # pragma: no cover - filesystem edge
        logger.debug("Local visual read failed for %s: %s", source, exc)
    return None
