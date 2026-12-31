from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel

from app.ui.layout_components import LeftAnchoredScrollArea


def test_editor_nested_scroll_resets_horizontal_offset_after_resize():
    app = QApplication.instance() or QApplication([])
    content = QLabel("wide content")
    content.setMinimumWidth(1800)
    scroll = LeftAnchoredScrollArea()
    scroll.setWidgetResizable(True)
    scroll.resize(360, 180)
    scroll.setWidget(content)
    scroll.show()
    app.processEvents()

    scroll.horizontalScrollBar().setValue(scroll.horizontalScrollBar().maximum())
    assert scroll.horizontalScrollBar().value() > 0

    content.setMinimumWidth(1900)
    content.updateGeometry()
    app.processEvents()
    app.processEvents()

    assert scroll.horizontalScrollBar().value() == 0


def test_left_anchored_scroll_survives_deletion_with_pending_timer():
    """A queued horizontal-scroll reset must not crash if the widget is
    deleted before the event loop runs the callback (libshiboken safety)."""
    import shiboken6
    from PySide6.QtCore import QEvent

    app = QApplication.instance() or QApplication([])
    scroll = LeftAnchoredScrollArea()
    content = QLabel("wide content")
    content.setMinimumWidth(1800)
    scroll.setWidget(content)
    scroll.show()

    # Trigger a few queued resets, then delete before they are processed.
    scroll._queue_reset_horizontal_scroll()
    scroll._queue_reset_horizontal_scroll()
    scroll.deleteLater()

    # Force the deferred deletion to run first, then drain remaining timers.
    # This reproduces the teardown ordering where a queued callback fires on an
    # already-deleted C++ object. It must not raise RuntimeError.
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    app.processEvents()

    assert not shiboken6.isValid(scroll)
