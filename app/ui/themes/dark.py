DARK_QSS = """
QWidget {
    background: #121417;
    color: #e7ebef;
    font-family: "Segoe UI", Arial, sans-serif;
    font-size: 10pt;
}
QMainWindow, QDialog {
    background: #121417;
}
QListWidget {
    background: #171a1f;
    border: 0;
    padding: 8px;
}
QListWidget::item {
    min-height: 34px;
    border-radius: 6px;
    padding-left: 10px;
}
QListWidget::item:selected {
    background: #2f6fed;
    color: white;
}
QPushButton {
    background: #242a31;
    border: 1px solid #39414d;
    border-radius: 6px;
    padding: 7px 10px;
    min-height: 34px;
}
QPushButton:hover {
    background: #2e3742;
}
QPushButton:pressed {
    background: #1f64d6;
}
QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox, QDoubleSpinBox, QTableWidget {
    background: #181c22;
    border: 1px solid #323a45;
    border-radius: 6px;
    selection-background-color: #2f6fed;
}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    min-height: 34px;
    padding: 4px 8px;
}
QTextEdit, QPlainTextEdit {
    padding: 6px 8px;
}
QScrollArea, QScrollArea > QWidget > QWidget {
    background: transparent;
    border: 0;
}
QHeaderView::section {
    background: #20262e;
    border: 0;
    border-right: 1px solid #323a45;
    padding: 6px;
}
QSlider::groove:horizontal {
    height: 6px;
    background: #313945;
    border-radius: 3px;
}
QSlider::handle:horizontal {
    width: 14px;
    margin: -5px 0;
    background: #2f6fed;
    border-radius: 7px;
}
QProgressBar {
    border: 1px solid #323a45;
    border-radius: 5px;
    text-align: center;
    background: #171a1f;
}
QProgressBar::chunk {
    background: #2f6fed;
    border-radius: 5px;
}
QGroupBox {
    border: 1px solid #323a45;
    border-radius: 8px;
    margin-top: 16px;
    padding: 12px;
    padding-top: 14px;
    font-size: 10.5pt;
    font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
    color: #f2f6fb;
}
"""
