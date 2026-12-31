from __future__ import annotations

from PySide6.QtWidgets import QFrame, QGridLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget


def setting_card(title: str, widget: QWidget, hint: str = "") -> QFrame:
    frame = QFrame()
    frame.setObjectName("settingCard")
    frame.setMinimumHeight(108)
    frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(14, 12, 14, 12)
    layout.setSpacing(8)

    title_label = QLabel(title)
    title_label.setObjectName("fieldLabel")
    layout.addWidget(title_label)

    if hint:
        hint_label = QLabel(hint)
        hint_label.setObjectName("fieldHint")
        hint_label.setWordWrap(True)
        layout.addWidget(hint_label)

    widget.setMinimumHeight(32)
    widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    layout.addWidget(widget)
    return frame


def settings_grid(cards: list[QFrame], columns: int = 3) -> QGridLayout:
    grid = QGridLayout()
    grid.setSpacing(10)
    for index, card in enumerate(cards):
        grid.addWidget(card, index // columns, index % columns)
    for column in range(columns):
        grid.setColumnStretch(column, 1)
    return grid
