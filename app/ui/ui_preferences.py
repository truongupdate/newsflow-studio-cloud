from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import QCheckBox, QComboBox, QDoubleSpinBox, QLineEdit, QSlider, QSpinBox, QWidget

_SKIP_WIDGET_NAMES = {
    "save_config_button",
}


def capture_widget_settings(tab: QWidget) -> dict[str, dict[str, Any]]:
    settings: dict[str, dict[str, Any]] = {}
    seen: set[int] = set()
    for name, widget in _iter_config_widgets(tab):
        if name.startswith("_") or name in _SKIP_WIDGET_NAMES or id(widget) in seen:
            continue
        if not isinstance(widget, QWidget):
            continue
        seen.add(id(widget))
        value = _widget_value(widget)
        if value is not None:
            settings[name] = value
    return settings


def restore_widget_settings(tab: QWidget, settings: dict[str, Any]) -> None:
    if not isinstance(settings, dict):
        return
    custom_widgets = dict(_iter_config_widgets(tab))
    for name, value in settings.items():
        widget = custom_widgets.get(str(name), getattr(tab, str(name), None))
        if not isinstance(widget, QWidget) or not isinstance(value, dict):
            continue
        _set_widget_value(widget, value)


def _iter_config_widgets(tab: QWidget):
    for name, widget in vars(tab).items():
        yield str(name), widget
    provider = getattr(tab, "configuration_widgets", None)
    if callable(provider):
        for name, widget in provider():
            yield str(name), widget


def _widget_value(widget: QWidget) -> dict[str, Any] | None:
    if isinstance(widget, QComboBox):
        data = _jsonable(widget.currentData())
        return {
            "type": "combo",
            "data": data,
            "text": widget.currentText(),
            "index": widget.currentIndex(),
        }
    if isinstance(widget, QCheckBox):
        return {"type": "checkbox", "checked": widget.isChecked()}
    if isinstance(widget, QDoubleSpinBox):
        return {"type": "spin", "value": widget.value()}
    if isinstance(widget, QSpinBox):
        return {"type": "spin", "value": widget.value()}
    if isinstance(widget, QSlider):
        return {"type": "slider", "value": widget.value()}
    if isinstance(widget, QLineEdit):
        if widget.echoMode() != QLineEdit.EchoMode.Normal or widget.isReadOnly():
            return None
        return {"type": "line_edit", "text": widget.text()}
    return None


def _set_widget_value(widget: QWidget, value: dict[str, Any]) -> None:
    kind = value.get("type")
    if kind == "combo" and isinstance(widget, QComboBox):
        if _set_combo_data(widget, value.get("data")):
            return
        text = str(value.get("text") or "")
        if text:
            index = widget.findText(text)
            if index >= 0:
                widget.setCurrentIndex(index)
                return
            if widget.isEditable():
                widget.setEditText(text)
                return
        try:
            index = int(value.get("index", -1))
        except (TypeError, ValueError):
            index = -1
        if 0 <= index < widget.count():
            widget.setCurrentIndex(index)
        return
    if kind == "checkbox" and isinstance(widget, QCheckBox):
        widget.setChecked(bool(value.get("checked")))
        return
    if kind == "spin" and isinstance(widget, (QSpinBox, QDoubleSpinBox)):
        try:
            widget.setValue(value.get("value"))
        except (TypeError, ValueError):
            pass
        return
    if kind == "slider" and isinstance(widget, QSlider):
        try:
            widget.setValue(int(value.get("value")))
        except (TypeError, ValueError):
            pass
        return
    if (
        kind == "line_edit"
        and isinstance(widget, QLineEdit)
        and widget.echoMode() == QLineEdit.EchoMode.Normal
        and not widget.isReadOnly()
    ):
        widget.setText(str(value.get("text") or ""))


def _set_combo_data(combo: QComboBox, target: Any) -> bool:
    for index in range(combo.count()):
        if _same_data(combo.itemData(index), target):
            combo.setCurrentIndex(index)
            return True
    return False


def _same_data(left: Any, right: Any) -> bool:
    if left == right:
        return True
    if isinstance(left, tuple) and isinstance(right, list):
        return list(left) == right
    if isinstance(left, list) and isinstance(right, tuple):
        return left == list(right)
    return False


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, tuple):
        return [_jsonable(item) for item in value]
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    return str(value)
