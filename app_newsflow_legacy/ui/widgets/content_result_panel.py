"""Content Result panel for viewing a completed Content Job's output.

File: app/ui/widgets/content_result_panel.py
Purpose: Display the full result of a completed Content Job (summary, script,
    caption, hashtags, keywords, thumbnail text, images, timeline) and provide
    a "Send to Video Studio" action.
Author: NewsFlow AI Team
Date: 2026-06-01
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app_newsflow_legacy.core.i18n import tr


class ContentResultPanel(QWidget):
    """Panel displaying a completed Content Job's result.

    Signals:
        send_to_video_requested: Emitted with job_id when Send to Video is clicked.
        close_requested: Emitted when the panel should be hidden.
    """

    send_to_video_requested = Signal(int)
    close_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._job_id: int | None = None
        self._build_ui()

    def _build_ui(self) -> None:
        """Build the result panel layout."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        # Header row.
        header = QHBoxLayout()
        self._title_label = QLabel(tr("content_result.title"))
        self._title_label.setObjectName("GroupLabel")
        header.addWidget(self._title_label)
        header.addStretch(1)

        self._close_btn = QPushButton("✕")
        self._close_btn.setMaximumWidth(28)
        self._close_btn.clicked.connect(self.close_requested.emit)
        header.addWidget(self._close_btn)
        layout.addLayout(header)

        # Scrollable content.
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        self._content_layout = QVBoxLayout(content)
        self._content_layout.setSpacing(8)

        self._summary_label = QLabel(tr("content_result.summary"))
        self._summary_label.setObjectName("GroupLabel")
        self._content_layout.addWidget(self._summary_label)
        self.summary_text = QPlainTextEdit()
        self.summary_text.setReadOnly(True)
        self.summary_text.setMaximumHeight(80)
        self._content_layout.addWidget(self.summary_text)

        self._script_label = QLabel(tr("content_result.script"))
        self._script_label.setObjectName("GroupLabel")
        self._content_layout.addWidget(self._script_label)
        self.script_text = QPlainTextEdit()
        self.script_text.setReadOnly(True)
        self.script_text.setMaximumHeight(120)
        self._content_layout.addWidget(self.script_text)

        self._caption_label = QLabel(tr("content_result.caption"))
        self._caption_label.setObjectName("GroupLabel")
        self._content_layout.addWidget(self._caption_label)
        self.caption_text = QPlainTextEdit()
        self.caption_text.setReadOnly(True)
        self.caption_text.setMaximumHeight(60)
        self._content_layout.addWidget(self.caption_text)

        self._hashtags_label = QLabel(tr("content_result.hashtags"))
        self._hashtags_label.setObjectName("GroupLabel")
        self._content_layout.addWidget(self._hashtags_label)
        self.hashtags_text = QLabel()
        self.hashtags_text.setWordWrap(True)
        self._content_layout.addWidget(self.hashtags_text)

        self._keywords_label = QLabel(tr("content_result.keywords"))
        self._keywords_label.setObjectName("GroupLabel")
        self._content_layout.addWidget(self._keywords_label)
        self.keywords_text = QLabel()
        self.keywords_text.setWordWrap(True)
        self._content_layout.addWidget(self.keywords_text)

        self._thumb_label = QLabel(tr("content_result.thumbnail_text"))
        self._thumb_label.setObjectName("GroupLabel")
        self._content_layout.addWidget(self._thumb_label)
        self.thumbnail_text = QLabel()
        self.thumbnail_text.setWordWrap(True)
        self._content_layout.addWidget(self.thumbnail_text)

        self._images_label = QLabel(tr("content_result.images"))
        self._images_label.setObjectName("GroupLabel")
        self._content_layout.addWidget(self._images_label)
        self.images_text = QLabel()
        self.images_text.setWordWrap(True)
        self._content_layout.addWidget(self.images_text)

        self._content_layout.addStretch(1)
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)

        # Send to Video Studio button.
        self.send_button = QPushButton(tr("content_result.send_to_video"))
        self.send_button.setObjectName("Primary")
        self.send_button.clicked.connect(self._on_send)
        layout.addWidget(self.send_button)

    def retranslate_ui(self) -> None:
        """Update static labels in the active language."""
        self._title_label.setText(tr("content_result.title"))
        self._summary_label.setText(tr("content_result.summary"))
        self._script_label.setText(tr("content_result.script"))
        self._caption_label.setText(tr("content_result.caption"))
        self._hashtags_label.setText(tr("content_result.hashtags"))
        self._keywords_label.setText(tr("content_result.keywords"))
        self._thumb_label.setText(tr("content_result.thumbnail_text"))
        self._images_label.setText(tr("content_result.images"))
        self.send_button.setText(tr("content_result.send_to_video"))

    def set_result(self, job_id: int, result: Any) -> None:
        """Populate the panel with a job's result.

        Args:
            job_id: The Content Job ID.
            result: A ContentJobResultView or similar object.
        """
        self._job_id = job_id
        self.summary_text.setPlainText(getattr(result, "summary", "") or "")
        self.script_text.setPlainText(getattr(result, "script_text", "") or "")
        self.caption_text.setPlainText(getattr(result, "caption", "") or "")

        hashtags = getattr(result, "hashtags", None) or []
        self.hashtags_text.setText(" ".join(hashtags))

        keywords = getattr(result, "keywords", None) or []
        self.keywords_text.setText(", ".join(keywords))

        self.thumbnail_text.setText(getattr(result, "thumbnail_text", "") or "")

        images = getattr(result, "images", None) or []
        self.images_text.setText(tr("content_result.images_selected", count=len(images)))

        self.send_button.setEnabled(True)

    def clear(self) -> None:
        """Clear the panel content."""
        self._job_id = None
        self.summary_text.clear()
        self.script_text.clear()
        self.caption_text.clear()
        self.hashtags_text.clear()
        self.keywords_text.clear()
        self.thumbnail_text.clear()
        self.images_text.clear()
        self.send_button.setEnabled(False)

    def _on_send(self) -> None:
        """Emit send_to_video_requested with the current job id."""
        if self._job_id is not None:
            self.send_to_video_requested.emit(self._job_id)
