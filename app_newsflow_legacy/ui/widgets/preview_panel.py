"""Preview panel for the Video Studio (Req 6).

File: app/ui/widgets/preview_panel.py
Purpose: A tabbed preview surface with Thumbnail, Timeline, Subtitle, and Video
    views. When no video is selected it shows an empty placeholder rather than
    an error (Req 6.2); :meth:`show_video` updates the surfaces to reflect the
    currently selected queue row (Req 6.3). The panel renders telemetry-free
    placeholders for surfaces without a real data source so it stays robust
    during early bring-up.
Author: NewsFlow AI Team — Video Studio stream
Date: 2026-06-01
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urlparse

from PySide6.QtCore import QSize, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QIcon, QKeyEvent, QPixmap
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app_newsflow_legacy.core.i18n import tr
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.ui.widgets.selection_checkboxes import (
    checked_list_rows,
    install_list_checkboxes,
    make_list_item_checkable,
)

logger = get_logger(__name__)

__all__ = ["PreviewData", "PreviewPanel"]

# Surface tab translation keys in display order.
_SURFACE_KEYS = (
    "video_studio.preview_thumbnail",
    "video_studio.preview_current_video",
    "video_studio.preview_timeline",
    "video_studio.preview_subtitle",
    "video_studio.preview_video",
)

_IMAGE_EXTENSIONS = {
    ".bmp",
    ".gif",
    ".jpeg",
    ".jpg",
    ".png",
    ".webp",
}

_IMAGE_PATH_ROLE = int(Qt.ItemDataRole.UserRole) + 1

_VIDEO_EXTENSIONS = {
    ".avi",
    ".mkv",
    ".mov",
    ".mp4",
    ".webm",
}

def _is_remote_path(path: str) -> bool:
    """Return whether ``path`` is an HTTP(S) image URL."""
    lowered = path.lower()
    return lowered.startswith("http://") or lowered.startswith("https://")

def _image_url(path: str) -> QUrl:
    """Build a Qt URL for a local image path or remote URL."""
    if _is_remote_path(path):
        return QUrl(path)
    return QUrl.fromLocalFile(str(Path(path).expanduser()))

def _image_name(path: str) -> str:
    """Return a compact label for a gallery tile."""
    if _is_remote_path(path):
        parsed = urlparse(path)
        tail = Path(parsed.path).name
        return tail or parsed.netloc or path
    return Path(path).name or path

def _dedupe_paths(paths: list[str | None]) -> list[str]:
    """Return non-empty paths in first-seen order."""
    result: list[str] = []
    seen: set[str] = set()
    for value in paths:
        path = str(value or "").strip()
        if not path or path in seen:
            continue
        seen.add(path)
        result.append(path)
    return result

def _discover_images(folder: str) -> list[str]:
    """Return supported image files in ``folder`` sorted by filename."""
    root = Path(folder).expanduser()
    if not root.is_dir():
        return []
    return [
        str(path)
        for path in sorted(root.iterdir(), key=lambda item: item.name.lower())
        if path.is_file() and path.suffix.lower() in _IMAGE_EXTENSIONS
    ]

def _discover_clips(folder: str) -> list[str]:
    """Return supported video files in ``folder`` sorted by filename."""
    root = Path(folder).expanduser()
    if not root.is_dir():
        return []
    return [
        str(path)
        for path in sorted(root.iterdir(), key=lambda item: item.name.lower())
        if path.is_file() and path.suffix.lower() in _VIDEO_EXTENSIONS
    ]


class _ImageListWidget(QListWidget):
    """Image gallery list that exposes Delete as a high-level signal."""

    delete_requested = Signal()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        """Delete selected images when the operator presses Delete/Backspace."""
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            self.delete_requested.emit()
            return
        super().keyPressEvent(event)


@dataclass
class PreviewData:
    """Inputs describing what to preview for a selected video.

    Attributes:
        video_id: The selected video id.
        title: Optional video/article title.
        thumbnail_path: Optional path to a thumbnail image.
        subtitle_text: Optional subtitle/narration text to preview.
        timeline_summary: Optional human-readable timeline description.
        video_path: Optional path to the rendered video file.
        image_paths: Ordered image paths/URLs gathered for the video.
        clip_paths: Scraped article video clip paths/URLs gathered for the video.
    """

    video_id: int
    title: str = ""
    thumbnail_path: str | None = None
    subtitle_text: str | None = None
    timeline_summary: str | None = None
    video_path: str | None = None
    image_paths: list[str] = field(default_factory=list)
    clip_paths: list[str] = field(default_factory=list)


class PreviewPanel(QWidget):
    """A tabbed preview with thumbnail/timeline/subtitle/video surfaces (Req 6).

    Starts in an empty placeholder state and updates via :meth:`show_video`.
    """

    images_changed = Signal(int, list)
    #: Emitted with (video_id, clip_paths) when the scraped-clip gallery changes.
    clips_changed = Signal(int, list)

    def __init__(self, parent: QWidget | None = None) -> None:
        """Build the four preview surfaces in their placeholder state.

        Args:
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self._video_id: int | None = None
        self._data: PreviewData | None = None
        self._build_ui()
        self.clear()

    def _build_ui(self) -> None:
        """Construct the tab widget and per-surface labels."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.tabs = QTabWidget()

        thumbnail_surface = QWidget()
        thumbnail_layout = QVBoxLayout(thumbnail_surface)
        thumbnail_layout.setContentsMargins(8, 8, 8, 8)
        thumbnail_layout.setSpacing(8)

        image_toolbar = QHBoxLayout()
        image_toolbar.setContentsMargins(0, 0, 0, 0)
        self.add_image_button = QPushButton(tr("video_studio.add_image"))
        self.add_folder_button = QPushButton(tr("video_studio.add_image_folder"))
        self.open_image_button = QPushButton(tr("video_studio.open_image"))
        self.edit_image_button = QPushButton(tr("video_studio.edit_image"))
        self.delete_image_button = QPushButton(tr("video_studio.delete_image"))
        self.delete_image_button.setObjectName("Ghost")
        image_toolbar.addWidget(self.add_image_button)
        image_toolbar.addWidget(self.add_folder_button)
        image_toolbar.addWidget(self.open_image_button)
        image_toolbar.addWidget(self.edit_image_button)
        image_toolbar.addWidget(self.delete_image_button)
        image_toolbar.addStretch(1)

        self.thumbnail_label = QLabel(tr("video_studio.no_selection"))
        self.thumbnail_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumbnail_label.setObjectName("PreviewSurface")
        self.thumbnail_label.setMinimumHeight(150)
        self.thumbnail_label.setWordWrap(True)

        self.image_list = _ImageListWidget()
        self.image_list.setObjectName("PreviewImageGallery")
        self.image_list.setViewMode(QListWidget.ViewMode.IconMode)
        self.image_list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.image_list.setMovement(QListWidget.Movement.Static)
        self.image_list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.image_list.setIconSize(QSize(112, 78))
        self.image_list.setGridSize(QSize(132, 116))
        self.image_list.setUniformItemSizes(True)
        self.image_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.image_list.setMinimumHeight(180)
        # Independent checkboxes: every ticked tile is rendered, and a plain
        # click never clears the other checkmarks (no Ctrl needed).
        install_list_checkboxes(self.image_list, couple_selection=False)

        # Scraped article videos shown right beside the still-image gallery, so
        # the operator sees both kinds of footage the render can cut to. The
        # clip gallery mirrors the image gallery: each tile has a render
        # checkbox (untick to keep a clip out of the video) and a right-click
        # menu (open / edit / enter URL/path / add / folder / delete).
        self.clips_label = QLabel(tr("video_studio.scraped_videos"))
        self.clips_label.setObjectName("GroupLabel")

        clip_toolbar = QHBoxLayout()
        clip_toolbar.setContentsMargins(0, 0, 0, 0)
        self.add_clip_button = QPushButton(tr("video_studio.add_clip"))
        self.add_clip_folder_button = QPushButton(tr("video_studio.add_clip_folder"))
        self.open_clip_button = QPushButton(tr("video_studio.open_clip"))
        self.edit_clip_button = QPushButton(tr("video_studio.edit_clip_path"))
        self.delete_clip_button = QPushButton(tr("video_studio.delete_clip"))
        self.delete_clip_button.setObjectName("Ghost")
        clip_toolbar.addWidget(self.add_clip_button)
        clip_toolbar.addWidget(self.add_clip_folder_button)
        clip_toolbar.addWidget(self.open_clip_button)
        clip_toolbar.addWidget(self.edit_clip_button)
        clip_toolbar.addWidget(self.delete_clip_button)
        clip_toolbar.addStretch(1)

        self.clip_list = _ImageListWidget()
        self.clip_list.setObjectName("PreviewClipGallery")
        self.clip_list.setViewMode(QListWidget.ViewMode.IconMode)
        self.clip_list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.clip_list.setMovement(QListWidget.Movement.Static)
        self.clip_list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.clip_list.setIconSize(QSize(112, 78))
        self.clip_list.setGridSize(QSize(132, 116))
        self.clip_list.setUniformItemSizes(True)
        self.clip_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.clip_list.setMinimumHeight(180)
        install_list_checkboxes(self.clip_list, couple_selection=False)

        thumbnail_layout.addLayout(image_toolbar)
        thumbnail_layout.addWidget(self.thumbnail_label)
        thumbnail_layout.addWidget(self.image_list, 1)

        # Dedicated "current videos" surface placed beside the images tab so
        # the operator can review scraped clips on their own tab.
        clips_surface = QWidget()
        clips_layout = QVBoxLayout(clips_surface)
        clips_layout.addWidget(self.clips_label)
        clips_layout.addLayout(clip_toolbar)
        clips_layout.addWidget(self.clip_list, 1)

        self.timeline_label = QLabel(tr("video_studio.no_selection"))
        self.timeline_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.timeline_label.setWordWrap(True)

        self.subtitle_label = QLabel(tr("video_studio.no_selection"))
        self.subtitle_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.subtitle_label.setWordWrap(True)

        self.video_label = QLabel(tr("video_studio.no_selection"))
        self.video_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.video_label.setWordWrap(True)

        for surface_widget, surface in zip(
            (
                thumbnail_surface,
                clips_surface,
                self.timeline_label,
                self.subtitle_label,
                self.video_label,
            ),
            _SURFACE_KEYS,
            strict=True,
        ):
            self.tabs.addTab(surface_widget, tr(surface))
        layout.addWidget(self.tabs)

        self.add_image_button.clicked.connect(self._on_add_images_clicked)
        self.add_folder_button.clicked.connect(self._on_add_folder_clicked)
        self.open_image_button.clicked.connect(self.open_selected_images)
        self.edit_image_button.clicked.connect(self._on_edit_image_clicked)
        self.delete_image_button.clicked.connect(self.delete_selected_images)
        self.image_list.itemSelectionChanged.connect(self._on_image_selection_changed)
        self.image_list.itemChanged.connect(self._on_image_checked_changed)
        self.image_list.itemDoubleClicked.connect(lambda _item: self.open_selected_images())
        self.image_list.customContextMenuRequested.connect(self._show_image_context_menu)
        self.image_list.delete_requested.connect(self.delete_selected_images)
        self.add_clip_button.clicked.connect(self._on_add_clips_clicked)
        self.add_clip_folder_button.clicked.connect(self._on_add_clip_folder_clicked)
        self.open_clip_button.clicked.connect(self.open_selected_clips)
        self.edit_clip_button.clicked.connect(self._on_edit_clip_path_clicked)
        self.delete_clip_button.clicked.connect(self.delete_selected_clips)
        self.clip_list.itemSelectionChanged.connect(self._update_clip_actions)
        self.clip_list.itemChanged.connect(self._on_clip_checked_changed)
        self.clip_list.itemDoubleClicked.connect(lambda _item: self.open_selected_clips())
        self.clip_list.customContextMenuRequested.connect(self._show_clip_context_menu)
        self.clip_list.delete_requested.connect(self.delete_selected_clips)

    @property
    def has_selection(self) -> bool:
        """Return whether a video is currently being previewed."""
        return self._video_id is not None

    def clear(self) -> None:
        """Reset all surfaces to the empty placeholder state (Req 6.2)."""
        self._video_id = None
        self._data = None
        self.image_list.clear()
        self.clip_list.clear()
        self.clip_list.setVisible(False)
        self.clips_label.setVisible(False)
        self.thumbnail_label.setPixmap(QPixmap())
        self.thumbnail_label.setText(tr("video_studio.no_selection"))
        self.timeline_label.setText(tr("video_studio.no_selection"))
        self.subtitle_label.setText(tr("video_studio.no_selection"))
        self.video_label.setText(tr("video_studio.no_selection"))
        self._update_image_actions()

    def show_video(self, data: PreviewData) -> None:
        """Update the surfaces to reflect the selected video (Req 6.3).

        Args:
            data: The preview inputs for the selected video.
        """
        image_paths = _dedupe_paths([data.thumbnail_path, *data.image_paths])
        effective_data = replace(
            data,
            thumbnail_path=image_paths[0] if image_paths else data.thumbnail_path,
            image_paths=image_paths,
        )
        self._video_id = effective_data.video_id
        self._data = effective_data

        self._set_image_paths(image_paths)
        self._set_clip_paths(list(effective_data.clip_paths))
        if not image_paths:
            self.thumbnail_label.setPixmap(QPixmap())
            self.thumbnail_label.setText(
                effective_data.title or tr("video_studio.no_thumbnail")
            )

        self.timeline_label.setText(
            effective_data.timeline_summary or tr("video_studio.timeline_not_generated")
        )
        self.subtitle_label.setText(
            effective_data.subtitle_text or tr("video_studio.no_subtitles")
        )
        if effective_data.video_path and Path(effective_data.video_path).is_file():
            self.video_label.setText(effective_data.video_path)
        else:
            self.video_label.setText(tr("video_studio.video_not_rendered"))

    def image_paths(self) -> list[str]:
        """Return all image paths currently shown in the gallery."""
        paths: list[str] = []
        for row in range(self.image_list.count()):
            item = self.image_list.item(row)
            value = item.data(_IMAGE_PATH_ROLE) if item is not None else None
            if value:
                paths.append(str(value))
        return paths

    def selected_image_paths(self) -> list[str]:
        """Return checked gallery image paths in visual row order.

        Only ticked tiles count: these are exactly the images that will be
        rendered into the video. The mouse highlight is irrelevant.
        """
        return [
            path
            for row in checked_list_rows(self.image_list)
            if (item := self.image_list.item(row)) is not None
            and (path := str(item.data(_IMAGE_PATH_ROLE) or ""))
        ]

    def _highlighted_image_paths(self) -> list[str]:
        """Return the highlighted (mouse-selected) tiles in row order.

        These drive single-tile operations (open/edit/delete) which act on what
        the operator clicked, independent of the render checkboxes.
        """
        rows = sorted(
            self.image_list.row(item) for item in self.image_list.selectedItems()
        )
        return [
            path
            for row in rows
            if (item := self.image_list.item(row)) is not None
            and (path := str(item.data(_IMAGE_PATH_ROLE) or ""))
        ]

    def add_image_paths(self, paths: list[str]) -> int:
        """Append image paths/URLs to the current gallery, skipping duplicates.

        Newly added images are checked (rendered) by default, and the existing
        tiles keep whatever checked state the operator already set.
        """
        if self._data is None:
            return 0
        before = self.image_paths()
        already_checked = set(self.selected_image_paths())
        updated = _dedupe_paths([*before, *paths])
        added = len(updated) - len(before)
        if added <= 0:
            return 0
        new_paths = set(updated) - set(before)
        self._set_image_paths(
            updated,
            selected_path=updated[-added],
            checked_paths=already_checked | new_paths,
        )
        self._sync_data_images(updated)
        self._emit_images_changed(updated)
        return added

    def delete_selected_images(self) -> int:
        """Remove the highlighted image tiles from the current gallery.

        Deletion acts on the highlighted (clicked) tiles rather than the render
        checkboxes, because every tile is checked by default — using checkboxes
        here would wipe the whole gallery on the first Delete.
        """
        target_paths = set(self._highlighted_image_paths())
        if not target_paths and self.image_list.currentItem() is not None:
            value = self.image_list.currentItem().data(_IMAGE_PATH_ROLE)
            if value:
                target_paths = {str(value)}
        if not target_paths:
            return 0
        before = self.image_paths()
        checked = set(self.selected_image_paths())
        updated = [path for path in before if path not in target_paths]
        # Preserve each surviving tile's checked state across the rebuild.
        self._set_image_paths(updated, checked_paths=checked - target_paths)
        self._sync_data_images(updated)
        self._emit_images_changed(updated)
        return len(target_paths)

    def edit_selected_image_path(self, new_path: str) -> bool:
        """Replace the selected image path/URL with ``new_path``."""
        if self._data is None:
            return False
        row = self._selected_image_row()
        paths = self.image_paths()
        replacement = str(new_path or "").strip()
        if row < 0 or row >= len(paths) or not replacement:
            return False
        if paths[row] == replacement:
            return False
        old_path = paths[row]
        checked = set(self.selected_image_paths())
        if old_path in checked:
            checked.discard(old_path)
            checked.add(replacement)
        paths[row] = replacement
        updated = _dedupe_paths(paths)
        selected_path = replacement if replacement in updated else None
        self._set_image_paths(
            updated,
            selected_path=selected_path,
            checked_paths=checked & set(updated),
        )
        self._sync_data_images(updated)
        self._emit_images_changed(updated)
        return True

    def open_selected_images(self) -> int:
        """Open the highlighted image(s) with the operating system/browser."""
        paths = self._highlighted_image_paths()
        if not paths and self.image_list.currentItem() is not None:
            value = self.image_list.currentItem().data(_IMAGE_PATH_ROLE)
            paths = [str(value)] if value else []
        opened = 0
        for path in paths:
            if QDesktopServices.openUrl(_image_url(path)):
                opened += 1
        return opened

    def _selected_image_row(self) -> int:
        """Return the row to edit/open from the current gallery selection."""
        current = self.image_list.currentItem()
        selected = self.image_list.selectedItems()
        if current is not None and (current.isSelected() or not selected):
            return self.image_list.row(current)
        if selected:
            return self.image_list.row(selected[0])
        return -1

    def _set_image_paths(
        self,
        paths: list[str],
        *,
        selected_path: str | None = None,
        checked_paths: set[str] | None = None,
    ) -> None:
        """Replace gallery items, checking tiles per ``checked_paths``.

        When ``checked_paths`` is ``None`` every tile starts checked so all
        gathered images (article + AI + DDGS) render unless the operator unticks
        some. Otherwise only the listed paths are checked. ``selected_path`` only
        sets which tile is *highlighted* for the large preview; it does not
        change which tiles are checked.
        """
        paths = _dedupe_paths(paths)
        self.image_list.blockSignals(True)
        try:
            self.image_list.clear()
            for path in paths:
                item = QListWidgetItem(_image_name(path))
                is_checked = True if checked_paths is None else path in checked_paths
                make_list_item_checkable(item, checked=is_checked)
                item.setData(_IMAGE_PATH_ROLE, path)
                item.setToolTip(path)
                icon = self._icon_for_path(path)
                if not icon.isNull():
                    item.setIcon(icon)
                self.image_list.addItem(item)
            if self.image_list.count() > 0:
                row_to_select = 0
                if selected_path in paths:
                    row_to_select = paths.index(str(selected_path))
                self.image_list.setCurrentRow(row_to_select)
                current = self.image_list.item(row_to_select)
                if current is not None:
                    current.setSelected(True)
        finally:
            self.image_list.blockSignals(False)
        self._on_image_selection_changed()

    def _set_clip_paths(
        self,
        paths: list[str],
        *,
        selected_path: str | None = None,
        checked_paths: set[str] | None = None,
    ) -> None:
        """Replace the scraped-video gallery items with checkable tiles.

        Mirrors :meth:`_set_image_paths`: when ``checked_paths`` is ``None``
        every tile starts checked so all scraped clips render unless the
        operator unticks some; otherwise only the listed paths are checked.
        Each tile shows a still grabbed from the clip when possible.
        """
        paths = _dedupe_paths(paths)
        self.clip_list.blockSignals(True)
        try:
            self.clip_list.clear()
            for clip_path in paths:
                item = QListWidgetItem(_image_name(clip_path))
                is_checked = True if checked_paths is None else clip_path in checked_paths
                make_list_item_checkable(item, checked=is_checked)
                item.setData(_IMAGE_PATH_ROLE, clip_path)
                item.setToolTip(clip_path)
                icon = self._icon_for_clip(clip_path)
                if not icon.isNull():
                    item.setIcon(icon)
                self.clip_list.addItem(item)
            if self.clip_list.count() > 0:
                row_to_select = 0
                if selected_path in paths:
                    row_to_select = paths.index(str(selected_path))
                self.clip_list.setCurrentRow(row_to_select)
                current = self.clip_list.item(row_to_select)
                if current is not None:
                    current.setSelected(True)
        finally:
            self.clip_list.blockSignals(False)
        has_clips = self.clip_list.count() > 0
        self.clip_list.setVisible(has_clips)
        self.clips_label.setVisible(has_clips)
        self._update_clip_actions()

    def clip_paths(self) -> list[str]:
        """Return all scraped-clip paths currently shown in the gallery."""
        paths: list[str] = []
        for row in range(self.clip_list.count()):
            item = self.clip_list.item(row)
            value = item.data(_IMAGE_PATH_ROLE) if item is not None else None
            if value:
                paths.append(str(value))
        return paths

    def selected_clip_paths(self) -> list[str]:
        """Return checked scraped-clip paths in visual row order.

        Only ticked tiles count: these are exactly the clips that will be
        rendered into the video. The mouse highlight is irrelevant.
        """
        return [
            path
            for row in checked_list_rows(self.clip_list)
            if (item := self.clip_list.item(row)) is not None
            and (path := str(item.data(_IMAGE_PATH_ROLE) or ""))
        ]

    def _highlighted_clip_paths(self) -> list[str]:
        """Return the highlighted (mouse-selected) clip tiles in row order."""
        rows = sorted(
            self.clip_list.row(item) for item in self.clip_list.selectedItems()
        )
        return [
            path
            for row in rows
            if (item := self.clip_list.item(row)) is not None
            and (path := str(item.data(_IMAGE_PATH_ROLE) or ""))
        ]

    def add_clip_paths(self, paths: list[str]) -> int:
        """Append clip paths/URLs to the gallery, skipping duplicates."""
        if self._data is None:
            return 0
        before = self.clip_paths()
        already_checked = set(self.selected_clip_paths())
        updated = _dedupe_paths([*before, *paths])
        added = len(updated) - len(before)
        if added <= 0:
            return 0
        new_paths = set(updated) - set(before)
        self._set_clip_paths(
            updated,
            selected_path=updated[-added],
            checked_paths=already_checked | new_paths,
        )
        self._sync_data_clips(updated)
        self._emit_clips_changed(updated)
        return added

    def delete_selected_clips(self) -> int:
        """Remove the highlighted clip tiles from the gallery."""
        target_paths = set(self._highlighted_clip_paths())
        if not target_paths and self.clip_list.currentItem() is not None:
            value = self.clip_list.currentItem().data(_IMAGE_PATH_ROLE)
            if value:
                target_paths = {str(value)}
        if not target_paths:
            return 0
        before = self.clip_paths()
        checked = set(self.selected_clip_paths())
        updated = [path for path in before if path not in target_paths]
        self._set_clip_paths(updated, checked_paths=checked - target_paths)
        self._sync_data_clips(updated)
        self._emit_clips_changed(updated)
        return len(target_paths)

    def edit_selected_clip_path(self, new_path: str) -> bool:
        """Replace the selected clip path/URL with ``new_path``."""
        if self._data is None:
            return False
        row = self._selected_clip_row()
        paths = self.clip_paths()
        replacement = str(new_path or "").strip()
        if row < 0 or row >= len(paths) or not replacement:
            return False
        if paths[row] == replacement:
            return False
        old_path = paths[row]
        checked = set(self.selected_clip_paths())
        if old_path in checked:
            checked.discard(old_path)
            checked.add(replacement)
        paths[row] = replacement
        updated = _dedupe_paths(paths)
        selected_path = replacement if replacement in updated else None
        self._set_clip_paths(
            updated,
            selected_path=selected_path,
            checked_paths=checked & set(updated),
        )
        self._sync_data_clips(updated)
        self._emit_clips_changed(updated)
        return True

    def open_selected_clips(self) -> int:
        """Open the highlighted clip(s) with the operating system/browser."""
        paths = self._highlighted_clip_paths()
        if not paths and self.clip_list.currentItem() is not None:
            value = self.clip_list.currentItem().data(_IMAGE_PATH_ROLE)
            paths = [str(value)] if value else []
        opened = 0
        for path in paths:
            if QDesktopServices.openUrl(_image_url(path)):
                opened += 1
        return opened

    def _selected_clip_row(self) -> int:
        """Return the row to edit/open from the current clip selection."""
        current = self.clip_list.currentItem()
        selected = self.clip_list.selectedItems()
        if current is not None and (current.isSelected() or not selected):
            return self.clip_list.row(current)
        if selected:
            return self.clip_list.row(selected[0])
        return -1

    def _sync_data_clips(self, paths: list[str]) -> None:
        """Keep the active PreviewData aligned with clip-gallery mutations."""
        if self._data is None:
            return
        self._data = replace(self._data, clip_paths=list(paths))

    def _emit_clips_changed(self, paths: list[str]) -> None:
        """Notify the owning page that this row's scraped clips changed."""
        if self._video_id is not None:
            self.clips_changed.emit(self._video_id, list(paths))

    def _on_clip_checked_changed(self, _item: QListWidgetItem) -> None:
        """React to a clip render checkbox toggle: re-sync data and notify."""
        if self._data is None:
            return
        paths = self.clip_paths()
        self._sync_data_clips(paths)
        self._emit_clips_changed(paths)
        self._update_clip_actions()

    def _update_clip_actions(self) -> None:
        """Enable clip actions according to highlight state."""
        has_data = self._data is not None
        highlighted_count = len(self._highlighted_clip_paths())
        if highlighted_count == 0 and self.clip_list.currentItem() is not None:
            highlighted_count = 1
        has_highlight = highlighted_count > 0
        self.add_clip_button.setEnabled(has_data)
        self.add_clip_folder_button.setEnabled(has_data)
        self.open_clip_button.setEnabled(has_highlight)
        self.edit_clip_button.setEnabled(highlighted_count == 1)
        self.delete_clip_button.setEnabled(has_highlight)

    def _on_add_clips_clicked(self) -> None:
        """Ask for one or more video files and add them to the gallery."""
        files, _filter = QFileDialog.getOpenFileNames(
            self,
            tr("video_studio.add_clip_title"),
            "",
            tr("video_studio.clip_file_filter"),
        )
        if files:
            self.add_clip_paths([str(path) for path in files])

    def _on_add_clip_folder_clicked(self) -> None:
        """Ask for a folder and add supported video files from it."""
        folder = QFileDialog.getExistingDirectory(
            self,
            tr("video_studio.add_clip_folder_title"),
            "",
        )
        if folder:
            self.add_clip_paths(_discover_clips(folder))

    def _on_edit_clip_path_clicked(self) -> None:
        """Ask for a replacement clip path/URL for the selected tile."""
        row = self._selected_clip_row()
        paths = self.clip_paths()
        if row < 0 or row >= len(paths):
            return
        text, accepted = QInputDialog.getText(
            self,
            tr("video_studio.edit_clip_path_title"),
            tr("video_studio.edit_clip_prompt"),
            text=paths[row],
        )
        if accepted:
            self.edit_selected_clip_path(text)

    def _show_clip_context_menu(self, pos: object) -> None:
        """Show clip actions for right-click gallery operations."""
        highlighted = self._highlighted_clip_paths()
        if not highlighted and self.clip_list.currentItem() is not None:
            highlighted = [str(self.clip_list.currentItem().data(_IMAGE_PATH_ROLE) or "")]
            highlighted = [p for p in highlighted if p]
        menu = QMenu(self)
        open_action = menu.addAction(tr("video_studio.open_clip"))
        open_action.setEnabled(bool(highlighted))
        edit_path_action = menu.addAction(tr("video_studio.edit_clip_path"))
        edit_path_action.setEnabled(len(highlighted) == 1)
        add_action = menu.addAction(tr("video_studio.add_clip"))
        add_folder_action = menu.addAction(tr("video_studio.add_clip_folder"))
        menu.addSeparator()
        delete_action = menu.addAction(tr("video_studio.delete_clip"))
        delete_action.setEnabled(bool(highlighted))
        action = menu.exec(self.clip_list.viewport().mapToGlobal(pos))
        if action == open_action:
            self.open_selected_clips()
        elif action == edit_path_action:
            self._on_edit_clip_path_clicked()
        elif action == add_action:
            self._on_add_clips_clicked()
        elif action == add_folder_action:
            self._on_add_clip_folder_clicked()
        elif action == delete_action:
            self.delete_selected_clips()

    def _icon_for_clip(self, path: str) -> QIcon:
        """Return a poster-frame icon for a local clip, or an empty icon."""
        if _is_remote_path(path):
            return QIcon()
        local_path = Path(path).expanduser()
        if not local_path.is_file():
            return QIcon()
        try:
            from PySide6.QtGui import QImage

            from app_newsflow_legacy.services.render_backend import _load_moviepy_classes

            video_clip_cls = _load_moviepy_classes()[-1]
            with video_clip_cls(str(local_path)) as clip:
                frame = clip.get_frame(min(0.5, max(0.0, float(clip.duration or 0.0))))
            height, width, _ = frame.shape
            image = QImage(
                bytes(frame.tobytes()), width, height, 3 * width, QImage.Format.Format_RGB888
            )
            pixmap = QPixmap.fromImage(image)
        except Exception:
            logger.debug("Failed to build preview thumbnail from video frame.", exc_info=True)
            return QIcon()
        if pixmap.isNull():
            return QIcon()
        return QIcon(
            pixmap.scaled(
                self.clip_list.iconSize(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )

    def _icon_for_path(self, path: str) -> QIcon:
        """Return a thumbnail icon for local images; remote URLs use text only."""
        if _is_remote_path(path):
            return QIcon()
        local_path = Path(path).expanduser()
        if not local_path.is_file():
            return QIcon()
        pixmap = QPixmap(str(local_path))
        if pixmap.isNull():
            return QIcon()
        return QIcon(
            pixmap.scaled(
                self.image_list.iconSize(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )

    def _sync_data_images(self, paths: list[str]) -> None:
        """Keep the active PreviewData aligned with gallery mutations."""
        if self._data is None:
            return
        selected = self.selected_image_paths()
        thumbnail = selected[0] if selected else (paths[0] if paths else None)
        self._data = replace(self._data, thumbnail_path=thumbnail, image_paths=list(paths))

    def _emit_images_changed(self, paths: list[str]) -> None:
        """Notify the owning page that this row's session images changed."""
        if self._video_id is not None:
            self.images_changed.emit(self._video_id, list(paths))

    def _on_image_selection_changed(self) -> None:
        """Update the large preview and action state for the highlighted tile."""
        highlighted = self._highlighted_image_paths()
        path = highlighted[0] if highlighted else None
        if path is None:
            current = self.image_list.currentItem()
            if current is not None:
                value = current.data(_IMAGE_PATH_ROLE)
                path = str(value) if value else None
        self.thumbnail_label.setPixmap(QPixmap())
        if path and not _is_remote_path(path) and Path(path).expanduser().is_file():
            pixmap = QPixmap(str(Path(path).expanduser()))
            if not pixmap.isNull():
                self.thumbnail_label.setPixmap(
                    pixmap.scaledToWidth(
                        360,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
                self.thumbnail_label.setText("")
            else:  # pragma: no cover - unreadable image edge
                self.thumbnail_label.setText(path)
        elif path:
            self.thumbnail_label.setText(path)
        elif self._data is not None:
            self.thumbnail_label.setText(self._data.title or tr("video_studio.no_thumbnail"))
        else:
            self.thumbnail_label.setText(tr("video_studio.no_selection"))
        if self._data is not None:
            self._sync_data_images(self.image_paths())
        self._update_image_actions()

    def _on_image_checked_changed(self, _item: QListWidgetItem) -> None:
        """React to a render checkbox toggle: re-sync data and notify the page."""
        if self._data is None:
            return
        paths = self.image_paths()
        self._sync_data_images(paths)
        self._emit_images_changed(paths)
        self._update_image_actions()

    def _update_image_actions(self) -> None:
        """Enable image actions according to highlight/checkbox state."""
        has_data = self._data is not None
        highlighted_count = len(self._highlighted_image_paths())
        if highlighted_count == 0 and self.image_list.currentItem() is not None:
            highlighted_count = 1
        has_highlight = highlighted_count > 0
        self.add_image_button.setEnabled(has_data)
        self.add_folder_button.setEnabled(has_data)
        self.open_image_button.setEnabled(has_highlight)
        self.edit_image_button.setEnabled(highlighted_count == 1)
        self.delete_image_button.setEnabled(has_highlight)

    def _on_add_images_clicked(self) -> None:
        """Ask for one or more image files and add them to the gallery."""
        files, _filter = QFileDialog.getOpenFileNames(
            self,
            tr("video_studio.add_image_title"),
            "",
            tr("video_studio.image_file_filter"),
        )
        if files:
            self.add_image_paths([str(path) for path in files])

    def _on_add_folder_clicked(self) -> None:
        """Ask for a folder and add supported image files from it."""
        folder = QFileDialog.getExistingDirectory(
            self,
            tr("video_studio.add_image_folder_title"),
            "",
        )
        if folder:
            self.add_image_paths(_discover_images(folder))

    def _on_edit_image_clicked(self) -> None:
        """Ask for a replacement image file for the selected tile."""
        row = self._selected_image_row()
        paths = self.image_paths()
        if row < 0 or row >= len(paths):
            return
        directory = ""
        current_path = paths[row]
        if current_path and not _is_remote_path(current_path):
            local_path = Path(current_path).expanduser()
            if local_path.is_file():
                directory = str(local_path.parent)
        file_path, _filter = QFileDialog.getOpenFileName(
            self,
            tr("video_studio.edit_image_title"),
            directory,
            tr("video_studio.image_file_filter"),
        )
        if file_path:
            self.edit_selected_image_path(str(file_path))

    def _on_edit_image_path_clicked(self) -> None:
        """Ask for a replacement image path/URL for the selected tile."""
        row = self._selected_image_row()
        paths = self.image_paths()
        if row < 0 or row >= len(paths):
            return
        text, accepted = QInputDialog.getText(
            self,
            tr("video_studio.edit_image_path_title"),
            tr("video_studio.edit_image_prompt"),
            text=paths[row],
        )
        if accepted:
            self.edit_selected_image_path(text)

    def _show_image_context_menu(self, pos: object) -> None:
        """Show image actions for right-click gallery operations."""
        highlighted = self._highlighted_image_paths()
        if not highlighted and self.image_list.currentItem() is not None:
            highlighted = [str(self.image_list.currentItem().data(_IMAGE_PATH_ROLE) or "")]
            highlighted = [p for p in highlighted if p]
        menu = QMenu(self)
        open_action = menu.addAction(tr("video_studio.open_image"))
        open_action.setEnabled(bool(highlighted))
        edit_action = menu.addAction(tr("video_studio.edit_image"))
        edit_action.setEnabled(len(highlighted) == 1)
        edit_path_action = menu.addAction(tr("video_studio.edit_image_path"))
        edit_path_action.setEnabled(len(highlighted) == 1)
        add_action = menu.addAction(tr("video_studio.add_image"))
        add_folder_action = menu.addAction(tr("video_studio.add_image_folder"))
        menu.addSeparator()
        delete_action = menu.addAction(tr("video_studio.delete_image"))
        delete_action.setEnabled(bool(highlighted))
        action = menu.exec(self.image_list.viewport().mapToGlobal(pos))
        if action == open_action:
            self.open_selected_images()
        elif action == edit_action:
            self._on_edit_image_clicked()
        elif action == edit_path_action:
            self._on_edit_image_path_clicked()
        elif action == add_action:
            self._on_add_images_clicked()
        elif action == add_folder_action:
            self._on_add_folder_clicked()
        elif action == delete_action:
            self.delete_selected_images()

    def retranslate_ui(self) -> None:
        """Refresh tab labels and placeholder text in the active language."""
        for index, key in enumerate(_SURFACE_KEYS):
            self.tabs.setTabText(index, tr(key))
        self.add_image_button.setText(tr("video_studio.add_image"))
        self.add_folder_button.setText(tr("video_studio.add_image_folder"))
        self.open_image_button.setText(tr("video_studio.open_image"))
        self.edit_image_button.setText(tr("video_studio.edit_image"))
        self.delete_image_button.setText(tr("video_studio.delete_image"))
        self.clips_label.setText(tr("video_studio.scraped_videos"))
        self.add_clip_button.setText(tr("video_studio.add_clip"))
        self.add_clip_folder_button.setText(tr("video_studio.add_clip_folder"))
        self.open_clip_button.setText(tr("video_studio.open_clip"))
        self.edit_clip_button.setText(tr("video_studio.edit_clip_path"))
        self.delete_clip_button.setText(tr("video_studio.delete_clip"))
        if self._data is None:
            self.clear()
        else:
            self.show_video(self._data)
