"""Thumbnail editor dialog (Requirement 12.3).

File: app/ui/dialogs/thumbnail_editor.py
Purpose: A PySide6 ``QGraphicsScene`` based editor that lets the user place a
    background frame and overlay headline text items that can be dragged,
    resized (by font size), and recolored. This satisfies the editor portion of
    the thumbnail generator (Requirement 12.3) and complements the automatic
    generation in :mod:`app.services.thumbnail_service`.
Author: NewsFlow AI Team — Content Generation stream
Date: 2026-05-31
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QPixmap
from PySide6.QtWidgets import (
    QColorDialog,
    QDialog,
    QGraphicsItem,
    QGraphicsPixmapItem,
    QGraphicsScene,
    QGraphicsTextItem,
    QGraphicsView,
    QHBoxLayout,
    QInputDialog,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app_newsflow_legacy.core.i18n import tr

# Default canvas size matches the YouTube thumbnail export (Req 12.5).
DEFAULT_CANVAS_SIZE = (1280, 720)
# Font-size step for the grow/shrink actions.
_FONT_STEP = 6
_MIN_FONT_SIZE = 8
_MAX_FONT_SIZE = 200


class EditableTextItem(QGraphicsTextItem):
    """A movable, resizable, recolorable headline text item.

    The item is draggable via the standard ``ItemIsMovable`` flag; resizing is
    performed by changing the font point size (:meth:`grow`/:meth:`shrink`) and
    recoloring by setting the default text color (:meth:`set_color`).
    """

    def __init__(self, text: str, parent: QGraphicsItem | None = None) -> None:
        """Initialize the text item with sensible default styling.

        Args:
            text: The initial headline text.
            parent: Optional parent graphics item.
        """
        super().__init__(text, parent)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsFocusable, True)
        font = QFont()
        font.setPointSize(48)
        font.setBold(True)
        self.setFont(font)
        self.setDefaultTextColor(QColor("#ffffff"))

    def grow(self, step: int = _FONT_STEP) -> int:
        """Increase the font size by ``step`` (capped) and return the new size.

        Args:
            step: Point-size increment.

        Returns:
            The resulting font point size.
        """
        return self._set_point_size(self.font().pointSize() + step)

    def shrink(self, step: int = _FONT_STEP) -> int:
        """Decrease the font size by ``step`` (floored) and return the new size.

        Args:
            step: Point-size decrement.

        Returns:
            The resulting font point size.
        """
        return self._set_point_size(self.font().pointSize() - step)

    def _set_point_size(self, size: int) -> int:
        """Clamp and apply a font point size.

        Args:
            size: The desired point size.

        Returns:
            The clamped point size actually applied.
        """
        clamped = max(_MIN_FONT_SIZE, min(size, _MAX_FONT_SIZE))
        font = self.font()
        font.setPointSize(clamped)
        self.setFont(font)
        return clamped

    def set_color(self, color: QColor) -> None:
        """Recolor the text.

        Args:
            color: The new text color.
        """
        self.setDefaultTextColor(color)


class ThumbnailEditorDialog(QDialog):
    """Modal editor for composing a thumbnail from a frame and text overlays.

    The dialog exposes a :class:`QGraphicsScene` with an optional background
    pixmap and any number of :class:`EditableTextItem` overlays. Toolbar actions
    add text, resize the selected item, recolor it, and remove it. The composed
    scene can be rendered to a PNG via :meth:`export_png`.
    """

    def __init__(
        self,
        *,
        background_path: Path | None = None,
        canvas_size: tuple[int, int] = DEFAULT_CANVAS_SIZE,
        parent: QWidget | None = None,
    ) -> None:
        """Initialize the editor dialog.

        Args:
            background_path: Optional background frame image to load.
            canvas_size: Scene size in pixels (defaults to 1280x720).
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self.setWindowTitle(tr("thumbnail_editor.title"))
        self._canvas_size = canvas_size
        self._scene = QGraphicsScene(0, 0, canvas_size[0], canvas_size[1], self)
        self._view = QGraphicsView(self._scene)
        self._background_item: QGraphicsPixmapItem | None = None
        self._build_ui()
        if background_path is not None:
            self.set_background(background_path)

    def _build_ui(self) -> None:
        """Construct the toolbar and graphics view layout."""
        layout = QVBoxLayout(self)

        toolbar = QHBoxLayout()
        self.add_text_button = QPushButton(tr("thumbnail_editor.add_text"))
        self.grow_button = QPushButton(tr("thumbnail_editor.larger"))
        self.shrink_button = QPushButton(tr("thumbnail_editor.smaller"))
        self.color_button = QPushButton(tr("thumbnail_editor.color"))
        self.remove_button = QPushButton(tr("thumbnail_editor.remove"))
        for button in (
            self.add_text_button,
            self.grow_button,
            self.shrink_button,
            self.color_button,
            self.remove_button,
        ):
            toolbar.addWidget(button)
        toolbar.addStretch(1)
        layout.addLayout(toolbar)

        layout.addWidget(self._view, 1)

        button_row = QHBoxLayout()
        self.export_button = QPushButton(tr("thumbnail_editor.export_png"))
        self.export_button.setObjectName("Primary")
        self.close_button = QPushButton(tr("thumbnail_editor.close"))
        button_row.addStretch(1)
        button_row.addWidget(self.export_button)
        button_row.addWidget(self.close_button)
        layout.addLayout(button_row)

        self.add_text_button.clicked.connect(self._on_add_text_clicked)
        self.grow_button.clicked.connect(lambda: self._resize_selected(grow=True))
        self.shrink_button.clicked.connect(lambda: self._resize_selected(grow=False))
        self.color_button.clicked.connect(self._on_color_clicked)
        self.remove_button.clicked.connect(self.remove_selected)
        self.close_button.clicked.connect(self.reject)

    def retranslate_ui(self) -> None:
        """Update dialog controls in the active language."""
        self.setWindowTitle(tr("thumbnail_editor.title"))
        self.add_text_button.setText(tr("thumbnail_editor.add_text"))
        self.grow_button.setText(tr("thumbnail_editor.larger"))
        self.shrink_button.setText(tr("thumbnail_editor.smaller"))
        self.color_button.setText(tr("thumbnail_editor.color"))
        self.remove_button.setText(tr("thumbnail_editor.remove"))
        self.export_button.setText(tr("thumbnail_editor.export_png"))
        self.close_button.setText(tr("thumbnail_editor.close"))

    def set_background(self, path: Path) -> bool:
        """Load a background frame image scaled to the canvas.

        Args:
            path: Path to the background image.

        Returns:
            True if the image loaded, False if it could not be read.
        """
        pixmap = QPixmap(str(path))
        if pixmap.isNull():
            return False
        scaled = pixmap.scaled(
            self._canvas_size[0],
            self._canvas_size[1],
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        if self._background_item is not None:
            self._scene.removeItem(self._background_item)
        self._background_item = self._scene.addPixmap(scaled)
        self._background_item.setZValue(-1)
        return True

    def add_text(self, text: str) -> EditableTextItem:
        """Add an editable text overlay to the scene.

        Args:
            text: The headline text to add.

        Returns:
            The created :class:`EditableTextItem`, added and selected.
        """
        item = EditableTextItem(text)
        self._scene.addItem(item)
        item.setPos(40, 40)
        self._scene.clearSelection()
        item.setSelected(True)
        return item

    @property
    def text_items(self) -> list[EditableTextItem]:
        """Return all editable text items currently in the scene."""
        return [i for i in self._scene.items() if isinstance(i, EditableTextItem)]

    def selected_text_item(self) -> EditableTextItem | None:
        """Return the currently selected text item, if any."""
        for item in self._scene.selectedItems():
            if isinstance(item, EditableTextItem):
                return item
        return None

    def remove_selected(self) -> None:
        """Remove the currently selected text item from the scene."""
        item = self.selected_text_item()
        if item is not None:
            self._scene.removeItem(item)

    def _resize_selected(self, *, grow: bool) -> None:
        """Grow or shrink the selected text item's font size.

        Args:
            grow: When True, enlarge; otherwise shrink.
        """
        item = self.selected_text_item()
        if item is None:
            return
        item.grow() if grow else item.shrink()

    def set_selected_color(self, color: QColor) -> None:
        """Recolor the selected text item.

        Args:
            color: The new color to apply.
        """
        item = self.selected_text_item()
        if item is not None:
            item.set_color(color)

    def _on_add_text_clicked(self) -> None:
        """Prompt for headline text and add it to the scene."""
        text, ok = QInputDialog.getText(
            self,
            tr("thumbnail_editor.add_text_dialog_title"),
            tr("thumbnail_editor.add_text_dialog_prompt"),
        )
        if ok and text:
            self.add_text(text)

    def _on_color_clicked(self) -> None:
        """Prompt for a color and apply it to the selected text item."""
        color = QColorDialog.getColor(parent=self)
        if color.isValid():
            self.set_selected_color(color)

    def export_png(self, path: Path) -> Path:
        """Render the composed scene to a PNG file.

        Args:
            path: Destination PNG path.

        Returns:
            The path written.
        """
        from PySide6.QtGui import QImage, QPainter

        image = QImage(
            self._canvas_size[0],
            self._canvas_size[1],
            QImage.Format.Format_ARGB32,
        )
        image.fill(QColor("#000000"))
        painter = QPainter(image)
        self._scene.render(painter)
        painter.end()
        path.parent.mkdir(parents=True, exist_ok=True)
        image.save(str(path))
        return path


__all__ = [
    "DEFAULT_CANVAS_SIZE",
    "EditableTextItem",
    "ThumbnailEditorDialog",
]
