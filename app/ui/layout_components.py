from __future__ import annotations

import json
from typing import Any

import shiboken6
from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QScrollArea,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.ui.ui_preferences import capture_widget_settings, restore_widget_settings


class LeftAnchoredScrollArea(QScrollArea):
    """Scroll area that snaps back to the left after layout changes."""

    def __init__(self):
        super().__init__()
        self.viewport().installEventFilter(self)
        self.horizontalScrollBar().rangeChanged.connect(self._reset_horizontal_scroll)

    def setWidget(self, widget: QWidget | None) -> None:  # noqa: N802 - Qt override
        previous = self.widget()
        if previous is not None:
            previous.removeEventFilter(self)
        super().setWidget(widget)
        if widget is not None:
            widget.installEventFilter(self)
        self._queue_reset_horizontal_scroll()

    def eventFilter(self, watched, event):  # noqa: N802 - Qt override
        if event.type() in {
            QEvent.Type.Resize,
            QEvent.Type.LayoutRequest,
            QEvent.Type.Show,
        }:
            self._queue_reset_horizontal_scroll()
        return super().eventFilter(watched, event)

    def _queue_reset_horizontal_scroll(self) -> None:
        # Bind the timer to this widget as its context object so Qt cancels the
        # pending callback automatically if the widget is destroyed before the
        # event loop processes it. Without this, a queued singleShot can fire on
        # an already-deleted C++ object and raise a RuntimeError (libshiboken).
        QTimer.singleShot(0, self, self._reset_horizontal_scroll)

    def _reset_horizontal_scroll(self, *_args) -> None:
        # Guard against the underlying C++ object having been deleted while a
        # queued signal/timer was still pending (e.g. during teardown).
        if not shiboken6.isValid(self):
            return
        self.horizontalScrollBar().setValue(0)


class MainContentWidget(QWidget):
    """Container for the uncluttered, task-first area of a tab."""

    def __init__(self):
        super().__init__()
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.layout.setSpacing(12)
        self.layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)


class ConfigPanelWidget(QWidget):
    """Container used inside the configuration popup for one configuration page."""

    def __init__(self):
        super().__init__()
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.layout.setSpacing(12)
        self.layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.layout.addStretch(1)

    def add_panel(self, frame: QWidget) -> None:
        self.layout.insertWidget(max(0, self.layout.count() - 1), frame)


class ConfigSummaryBar(QWidget):
    def __init__(self):
        super().__init__()
        self.layout = QHBoxLayout(self)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.layout.setSpacing(8)
        self._chips: list[QLabel] = []
        self.layout.addStretch(1)

    def set_items(self, items: list[str]) -> None:
        for chip in self._chips:
            self.layout.removeWidget(chip)
            chip.deleteLater()
        self._chips = []
        clean_items = [str(item).strip() for item in items if str(item).strip()]
        self.setVisible(bool(clean_items))
        for index, item in enumerate(clean_items):
            chip = QLabel(item)
            chip.setObjectName("summaryChip")
            chip.setMinimumHeight(24)
            self.layout.insertWidget(index, chip)
            self._chips.append(chip)


class RightConfigDrawer(QDialog):
    """Large modal configuration popup.

    The old name is kept so existing tab code does not need to change.
    """

    def __init__(self, owner: QWidget, title: str = "Cấu hình"):
        super().__init__(owner)
        self.owner = owner
        self._snapshot: dict[str, dict[str, Any]] = {}
        self.setObjectName("configDrawer")
        self.setWindowTitle(title)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setMinimumSize(900, 620)
        self.resize(1020, 720)

        self.root = QVBoxLayout(self)
        self.root.setContentsMargins(16, 16, 16, 16)
        self.root.setSpacing(12)

        header = QHBoxLayout()
        label = QLabel(title)
        label.setObjectName("panelTitle")
        header.addWidget(label, 1)
        self.close_button = QToolButton()
        self.close_button.setText("×")
        self.close_button.setToolTip("Bỏ thay đổi và đóng")
        self.close_button.setObjectName("secondaryButton")
        self.close_button.clicked.connect(self.cancel_changes)
        header.addWidget(self.close_button)
        self.root.addLayout(header)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("configSubTabs")
        self.tabs.setDocumentMode(True)
        self.tabs.setUsesScrollButtons(True)
        self.root.addWidget(self.tabs, 1)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.reset_button = QPushButton("Khôi phục mặc định")
        self.copy_button = QPushButton("Sao chép cấu hình")
        self.cancel_button = QPushButton("Bỏ")
        self.apply_button = QPushButton("Áp dụng")
        self.save_button = QPushButton("Lưu cấu hình")
        self.save_button.setObjectName("primaryButton")
        for button in (
            self.reset_button,
            self.copy_button,
            self.cancel_button,
            self.apply_button,
            self.save_button,
        ):
            button.setMinimumHeight(36)
            footer.addWidget(button)
        self.root.addLayout(footer)

        self.reset_button.clicked.connect(self.reset_defaults)
        self.copy_button.clicked.connect(self.copy_config)
        self.cancel_button.clicked.connect(self.cancel_changes)
        self.apply_button.clicked.connect(self.apply_changes)
        self.save_button.clicked.connect(self.save_config)

    def add_tab(self, title: str) -> ConfigPanelWidget:
        page = ConfigPanelWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setWidget(page)
        self.tabs.addTab(scroll, title)
        return page

    def open_drawer(self) -> None:
        self._snapshot = capture_widget_settings(self.owner)
        _call_optional(self.owner, "update_config_summary")
        self._fit_to_owner()
        self.open()
        self.raise_()
        self.activateWindow()

    def close_drawer(self) -> None:
        self.accept()

    def cancel_changes(self) -> None:
        restore_widget_settings(self.owner, self._snapshot)
        _call_optional(self.owner, "update_config_summary")
        self.close_drawer()

    def apply_changes(self) -> None:
        _call_optional(self.owner, "update_config_summary")
        self.close_drawer()

    def save_config(self) -> None:
        _call_optional(self.owner, "update_config_summary")
        signal = getattr(self.owner, "save_config_requested", None)
        if signal is not None:
            signal.emit()
        self.close_drawer()

    def reset_defaults(self) -> None:
        if _call_optional(self.owner, "restore_default_config"):
            _call_optional(self.owner, "update_config_summary")

    def copy_config(self) -> None:
        data = capture_widget_settings(self.owner)
        QApplication.clipboard().setText(json.dumps(data, ensure_ascii=False, indent=2))
        _call_optional(self.owner, "log_requested", "Đã sao chép cấu hình tab vào clipboard.")

    def reject(self) -> None:
        self.cancel_changes()

    def _fit_to_owner(self) -> None:
        window = self.owner.window()
        if window is None:
            return
        geometry = window.frameGeometry()
        width = min(max(900, int(geometry.width() * 0.72)), max(900, geometry.width() - 120))
        height = min(max(620, int(geometry.height() * 0.78)), max(620, geometry.height() - 100))
        self.resize(width, height)
        frame = self.frameGeometry()
        frame.moveCenter(geometry.center())
        self.move(frame.topLeft())


class ProgressSection(QFrame):
    def __init__(self, title: str = "Tiến trình / Log"):
        super().__init__()
        self.setObjectName("panel")
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(14, 14, 14, 14)
        self.layout.setSpacing(10)
        label = QLabel(title)
        label.setObjectName("panelTitle")
        self.layout.addWidget(label)


class VideoInputSection(QFrame):
    def __init__(self, title: str = "Nguồn đầu vào"):
        super().__init__()
        self.setObjectName("panel")
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(14, 14, 14, 14)
        self.layout.setSpacing(10)
        label = QLabel(title)
        label.setObjectName("panelTitle")
        self.layout.addWidget(label)


class OutputSection(QFrame):
    def __init__(self, title: str = "Kết quả"):
        super().__init__()
        self.setObjectName("panel")
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(14, 14, 14, 14)
        self.layout.setSpacing(10)
        label = QLabel(title)
        label.setObjectName("panelTitle")
        self.layout.addWidget(label)


def _call_optional(owner: QWidget, name: str, *args: Any) -> bool:
    target = getattr(owner, name, None)
    if callable(target):
        target(*args)
        return True
    if target is not None and hasattr(target, "emit"):
        target.emit(*args)
        return True
    return False
