"""Checkbox helpers for selectable Qt tables and lists."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QListWidget, QListWidgetItem, QTableWidget, QTableWidgetItem

_TABLE_INSTALLED = "selection_checkboxes_installed"
_LIST_INSTALLED = "selection_checkboxes_installed"
_SYNCING = "selection_checkboxes_syncing"


def make_checkable_item(
    text: object = "",
    *,
    data: object | None = None,
    checked: bool = False,
) -> QTableWidgetItem:
    """Return a read-only table item with a visible checkbox."""
    item = QTableWidgetItem(str(text))
    item.setFlags(
        Qt.ItemFlag.ItemIsEnabled
        | Qt.ItemFlag.ItemIsSelectable
        | Qt.ItemFlag.ItemIsUserCheckable
    )
    item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
    if data is not None:
        item.setData(Qt.ItemDataRole.UserRole, data)
    return item


def make_list_item_checkable(
    item: QListWidgetItem,
    *,
    checked: bool = False,
) -> QListWidgetItem:
    """Mark an existing list item as selectable via checkbox."""
    item.setFlags(
        item.flags()
        | Qt.ItemFlag.ItemIsEnabled
        | Qt.ItemFlag.ItemIsSelectable
        | Qt.ItemFlag.ItemIsUserCheckable
    )
    item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
    return item


def install_table_checkboxes(table: QTableWidget, *, column: int = 0) -> None:
    """Wire click-anywhere-on-row to toggle the row's checkbox.

    Checkboxes are independent of Qt's selection model — clicking a row toggles
    its checkbox without clearing other checked rows. No Ctrl needed.
    """
    if table.property(_TABLE_INSTALLED):
        return
    table.setProperty(_TABLE_INSTALLED, True)
    table.setProperty("selection_checkboxes_column", int(column))

    def _on_cell_clicked(row: int, col: int) -> None:
        """Toggle the checkbox when any cell in the row is clicked."""
        if table.property(_SYNCING):
            return
        # Column 0 (the checkbox cell) is handled by Qt's built-in toggle on
        # click — we only need to handle clicks on OTHER columns.
        if col == column:
            return
        item = table.item(row, column)
        if item is None or not item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
            return
        table.setProperty(_SYNCING, True)
        try:
            new_state = (
                Qt.CheckState.Unchecked
                if item.checkState() == Qt.CheckState.Checked
                else Qt.CheckState.Checked
            )
            item.setCheckState(new_state)
        finally:
            table.setProperty(_SYNCING, False)

    def _on_item_changed(item: QTableWidgetItem) -> None:
        """Accept programmatic checkbox changes (e.g. select-all)."""
        if table.property(_SYNCING) or item.column() != column:
            return
        if not item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
            return
        # No further action needed — the checkbox state is the truth.

    table.cellClicked.connect(_on_cell_clicked)
    table.itemChanged.connect(_on_item_changed)


def install_list_checkboxes(widget: QListWidget, *, couple_selection: bool = True) -> None:
    """Wire list item checkboxes for easy multi-select.

    In a QListWidget with ``ItemIsUserCheckable``, Qt natively toggles the
    checkbox on any click within the item row (not just the indicator). So we
    do NOT add an extra ``itemClicked`` toggle — that would double-toggle and
    cancel itself out.

    We only connect ``itemChanged`` to optionally keep selection in sync.

    Args:
        widget: The list whose item checkboxes should drive selection.
        couple_selection: When ``True`` (default) checking an item also selects
            it and vice-versa. When ``False`` the checkboxes act as independent
            multi-select toggles decoupled from the selection highlight.
    """
    if widget.property(_LIST_INSTALLED):
        return
    widget.setProperty(_LIST_INSTALLED, True)

    if not couple_selection:
        # Independent checkboxes: Qt toggles on click, nothing else to wire.
        return

    def _on_item_changed(item: QListWidgetItem) -> None:
        if widget.property(_SYNCING):
            return
        if not item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
            return
        widget.setProperty(_SYNCING, True)
        try:
            item.setSelected(item.checkState() == Qt.CheckState.Checked)
            if item.isSelected():
                widget.setCurrentItem(item)
        finally:
            widget.setProperty(_SYNCING, False)

    widget.itemChanged.connect(_on_item_changed)


def checked_or_selected_table_rows(table: QTableWidget, *, column: int = 0) -> list[int]:
    """Return checked rows, falling back to highlighted rows."""
    checked = checked_table_rows(table, column=column)
    return checked if checked else _selected_table_rows(table)


def checked_table_rows(table: QTableWidget, *, column: int = 0) -> list[int]:
    """Return rows whose checkbox in ``column`` is checked."""
    rows: list[int] = []
    for row in range(table.rowCount()):
        item = table.item(row, column)
        if item is None or not _has_checkbox_state(item):
            continue
        if item.checkState() == Qt.CheckState.Checked:
            rows.append(row)
    return rows


def checked_or_selected_list_rows(widget: QListWidget) -> list[int]:
    """Return checked list rows, falling back to highlighted rows."""
    checked = checked_list_rows(widget)
    return checked if checked else _selected_list_rows(widget)


def checked_list_rows(widget: QListWidget) -> list[int]:
    """Return rows whose list-item checkbox is checked."""
    rows: list[int] = []
    for row in range(widget.count()):
        item = widget.item(row)
        if item is None or not _has_checkbox_state(item):
            continue
        if item.checkState() == Qt.CheckState.Checked:
            rows.append(row)
    return rows


def set_table_checkboxes(
    table: QTableWidget,
    checked: bool,
    *,
    column: int = 0,
) -> int:
    """Set every checkable table row in ``column`` to one state.

    Signals are intentionally left enabled so page-level counters and backing
    selection sets stay in sync with the bulk operation.
    """
    state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
    changed = 0
    for row in range(table.rowCount()):
        item = table.item(row, column)
        if item is None or not _has_checkbox_state(item):
            continue
        item.setCheckState(state)
        changed += 1
    return changed

def set_list_checkboxes(widget: QListWidget, checked: bool) -> int:
    """Set every checkable list item to one state."""
    state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
    changed = 0
    for row in range(widget.count()):
        item = widget.item(row)
        if item is None or not _has_checkbox_state(item):
            continue
        item.setCheckState(state)
        changed += 1
    return changed

def _has_checkbox_state(item: QTableWidgetItem | QListWidgetItem) -> bool:
    """Return whether an item is an actual visible checkbox item."""
    return bool(
        item.flags() & Qt.ItemFlag.ItemIsUserCheckable
        and item.data(Qt.ItemDataRole.CheckStateRole) is not None
    )

def _selected_table_rows(table: QTableWidget) -> list[int]:
    rows: set[int] = set()
    selection = table.selectionModel()
    if selection is not None:
        rows.update(index.row() for index in selection.selectedRows())
    rows.update(index.row() for index in table.selectedIndexes())
    current = table.currentRow()
    if current >= 0 and rows:
        rows.add(current)
    return sorted(row for row in rows if 0 <= row < table.rowCount())


def _selected_list_rows(widget: QListWidget) -> list[int]:
    rows = {widget.row(item) for item in widget.selectedItems()}
    current = widget.currentRow()
    if current >= 0 and rows:
        rows.add(current)
    return sorted(row for row in rows if 0 <= row < widget.count())


def _set_table_row_selected(table: QTableWidget, row: int, selected: bool) -> None:
    if not 0 <= row < table.rowCount():
        return
    if selected:
        table.setCurrentCell(row, max(0, int(table.property("selection_checkboxes_column") or 0)))
    for column in range(table.columnCount()):
        cell = table.item(row, column)
        if cell is not None:
            cell.setSelected(selected)
