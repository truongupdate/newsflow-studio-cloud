"""
Shared UI components for managing groups in YouTube and Facebook managers.
Provides group creation, editing, deletion, and assignment dialogs.
"""
from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.core.i18n import tr


class GroupManagerDialog(QDialog):
    """Dialog for creating/editing groups and managing items in groups."""

    def __init__(
        self,
        parent: QWidget | None = None,
        namespace: str = "youtube_manager",  # or "facebook_manager"
        existing_groups: dict[str, list[str]] | None = None,
        all_items: dict[str, str] | None = None,  # id -> name mapping
        edit_group: str | None = None,
    ):
        super().__init__(parent)
        self.namespace = namespace
        self.existing_groups = existing_groups or {}
        self.all_items = all_items or {}
        self.edit_group = edit_group

        self.setWindowTitle(tr(f"{namespace}.group_dialog_title"))
        self.setMinimumWidth(500)
        self.setMinimumHeight(400)

        self.init_ui()

    def init_ui(self):
        layout = QVBoxLayout(self)

        # Group name input
        form_layout = QFormLayout()
        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText(tr(f"{self.namespace}.group_name_placeholder"))

        if self.edit_group:
            self.name_input.setText(self.edit_group)
            self.name_input.setEnabled(False)  # Don't allow renaming

        form_layout.addRow(tr(f"{self.namespace}.group_name"), self.name_input)
        layout.addLayout(form_layout)

        # Items selection area
        items_label_key = "group_select_channels" if "youtube" in self.namespace else "group_select_accounts"
        items_label = QLabel(tr(self.namespace, items_label_key))
        layout.addWidget(items_label)

        # Scrollable list of items with checkboxes
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll_widget = QWidget()
        scroll_layout = QVBoxLayout(scroll_widget)

        self.item_checkboxes: dict[str, QCheckBox] = {}
        current_group_items = self.existing_groups.get(self.edit_group, []) if self.edit_group else []

        for item_id, item_name in sorted(self.all_items.items(), key=lambda x: x[1]):
            checkbox = QCheckBox(item_name)
            checkbox.setChecked(item_id in current_group_items)
            self.item_checkboxes[item_id] = checkbox
            scroll_layout.addWidget(checkbox)

        scroll_layout.addStretch()
        scroll.setWidget(scroll_widget)
        layout.addWidget(scroll)

        # Buttons
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        cancel_btn = QPushButton(tr("common.cancel"))
        cancel_btn.clicked.connect(self.reject)
        btn_layout.addWidget(cancel_btn)

        save_btn = QPushButton(tr("common.save"))
        save_btn.clicked.connect(self.accept)
        save_btn.setDefault(True)
        btn_layout.addWidget(save_btn)

        layout.addLayout(btn_layout)

    def get_group_name(self) -> str:
        return self.name_input.text().strip()

    def get_selected_items(self) -> list[str]:
        """Return list of item IDs that are checked."""
        return [item_id for item_id, checkbox in self.item_checkboxes.items() if checkbox.isChecked()]


class GroupListWidget(QWidget):
    """Widget showing list of groups with edit/delete buttons."""

    group_changed = Signal()  # Emitted when groups are modified

    def __init__(
        self,
        parent: QWidget | None = None,
        namespace: str = "youtube_manager",
        get_groups_callback: Callable[[], dict[str, list[str]]] | None = None,
        get_items_callback: Callable[[], dict[str, str]] | None = None,
        save_groups_callback: Callable[[dict[str, list[str]]], None] | None = None,
    ):
        super().__init__(parent)
        self.namespace = namespace
        self.get_groups_callback = get_groups_callback or (lambda: {})
        self.get_items_callback = get_items_callback or (lambda: {})
        self.save_groups_callback = save_groups_callback or (lambda x: None)

        self.init_ui()
        self.refresh_groups()

    def init_ui(self):
        layout = QVBoxLayout(self)

        # Title
        title = QLabel(f"<b>{tr(self.namespace, 'manage_groups')}</b>")
        layout.addWidget(title)

        # List of groups
        self.group_list = QListWidget()
        self.group_list.setAlternatingRowColors(True)
        layout.addWidget(self.group_list)

        # Buttons
        btn_layout = QHBoxLayout()

        add_btn = QPushButton(tr(f"{self.namespace}.group_add"))
        add_btn.clicked.connect(self.add_group)
        btn_layout.addWidget(add_btn)

        edit_btn = QPushButton(tr(f"{self.namespace}.group_edit"))
        edit_btn.clicked.connect(self.edit_group)
        btn_layout.addWidget(edit_btn)

        delete_btn = QPushButton(tr(f"{self.namespace}.group_delete"))
        delete_btn.clicked.connect(self.delete_group)
        btn_layout.addWidget(delete_btn)

        btn_layout.addStretch()
        layout.addLayout(btn_layout)

    def refresh_groups(self):
        """Refresh the list of groups."""
        self.group_list.clear()
        groups = self.get_groups_callback()

        for group_name, item_ids in sorted(groups.items()):
            item = QListWidgetItem(f"{group_name} ({len(item_ids)})")
            item.setData(Qt.ItemDataRole.UserRole, group_name)
            self.group_list.addItem(item)

    def add_group(self):
        """Show dialog to add a new group."""
        dialog = GroupManagerDialog(
            parent=self,
            namespace=self.namespace,
            existing_groups=self.get_groups_callback(),
            all_items=self.get_items_callback(),
        )

        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        group_name = dialog.get_group_name()
        if not group_name:
            QMessageBox.warning(self, tr("common.error"), tr(f"{self.namespace}.group_name_required"))
            return

        groups = self.get_groups_callback()
        if group_name in groups:
            QMessageBox.warning(self, tr("common.error"), tr(f"{self.namespace}.group_already_exists"))
            return

        groups[group_name] = dialog.get_selected_items()
        self.save_groups_callback(groups)
        self.refresh_groups()
        self.group_changed.emit()

        QMessageBox.information(
            self,
            tr("common.success"),
            tr(f"{self.namespace}.group_created").format(name=group_name),
        )

    def edit_group(self):
        """Show dialog to edit selected group."""
        current_item = self.group_list.currentItem()
        if not current_item:
            QMessageBox.warning(self, tr("common.error"), tr(f"{self.namespace}.select_group_first"))
            return

        group_name = current_item.data(Qt.ItemDataRole.UserRole)

        dialog = GroupManagerDialog(
            parent=self,
            namespace=self.namespace,
            existing_groups=self.get_groups_callback(),
            all_items=self.get_items_callback(),
            edit_group=group_name,
        )

        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        groups = self.get_groups_callback()
        groups[group_name] = dialog.get_selected_items()
        self.save_groups_callback(groups)
        self.refresh_groups()
        self.group_changed.emit()

        QMessageBox.information(
            self,
            tr("common.success"),
            tr(f"{self.namespace}.group_updated").format(name=group_name),
        )

    def delete_group(self):
        """Delete selected group after confirmation."""
        current_item = self.group_list.currentItem()
        if not current_item:
            QMessageBox.warning(self, tr("common.error"), tr(f"{self.namespace}.select_group_first"))
            return

        group_name = current_item.data(Qt.ItemDataRole.UserRole)

        reply = QMessageBox.question(
            self,
            tr("common.confirm"),
            tr(f"{self.namespace}.confirm_delete_group").format(name=group_name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )

        if reply != QMessageBox.StandardButton.Yes:
            return

        groups = self.get_groups_callback()
        del groups[group_name]
        self.save_groups_callback(groups)
        self.refresh_groups()
        self.group_changed.emit()

        QMessageBox.information(
            self,
            tr("common.success"),
            tr(f"{self.namespace}.group_deleted").format(name=group_name),
        )


def show_group_manager(
    parent: QWidget,
    namespace: str,
    get_groups_callback: Callable[[], dict[str, list[str]]],
    get_items_callback: Callable[[], dict[str, str]],
    save_groups_callback: Callable[[dict[str, list[str]]], None],
) -> QDialog:
    """Convenience function to show group manager dialog."""
    dialog = QDialog(parent)
    dialog.setWindowTitle(tr(f"{namespace}.manage_groups"))
    dialog.setMinimumWidth(600)
    dialog.setMinimumHeight(500)

    layout = QVBoxLayout(dialog)
    group_widget = GroupListWidget(
        parent=dialog,
        namespace=namespace,
        get_groups_callback=get_groups_callback,
        get_items_callback=get_items_callback,
        save_groups_callback=save_groups_callback,
    )
    layout.addWidget(group_widget)

    return dialog
