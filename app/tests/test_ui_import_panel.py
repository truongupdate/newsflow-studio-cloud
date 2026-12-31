from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QHeaderView, QScrollArea

from app.core.services.auto_pipeline_service import PIPELINE_STEPS
from app.ui.windows.main_window import MainWindow


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def window(qapp):
    ui = MainWindow()
    ui.show()
    qapp.processEvents()
    yield ui
    ui.close()
    qapp.processEvents()


def _combo_texts(combo):
    return [combo.itemText(index) for index in range(combo.count())]


def test_right_panels_are_scroll_areas(window):
    for index in range(window.panels.count()):
        panel = window.panels.widget(index)
        assert isinstance(panel, QScrollArea)
        assert panel.widgetResizable()
        assert panel.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff


def test_import_panel_scrolls_at_small_heights(window, qapp):
    window._select_section("import")
    scroll = window.panels.currentWidget()
    assert isinstance(scroll, QScrollArea)

    for height in (900, 720, 600):
        window.resize(1440, height)
        qapp.processEvents()
        assert scroll.viewport().width() > 0
        if height <= 720:
            assert scroll.widget().sizeHint().height() > scroll.viewport().height()
            assert scroll.verticalScrollBar().maximum() > 0


def test_import_panel_disables_controls_while_importing(window):
    window._set_import_state(True, "C:/videos/movie.mp4")

    assert window.import_running
    assert not window.local_import_button.isEnabled()
    assert not window.url_import_button.isEnabled()
    assert not window.url_input.isEnabled()
    assert "movie.mp4" in window.metadata_view.toPlainText()

    window._set_import_state(False)

    assert not window.import_running
    assert window.local_import_button.isEnabled()
    assert window.url_import_button.isEnabled()
    assert window.url_input.isEnabled()


def test_auto_status_table_layout_and_tooltip(window, qapp):
    table = window.auto_status_table
    assert table.minimumHeight() >= 230
    assert table.horizontalHeader().sectionResizeMode(2) == QHeaderView.ResizeMode.Stretch
    assert table.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff

    first_step = PIPELINE_STEPS[0][0]
    window._update_auto_pipeline_status_table(
        {
            first_step: {
                "status": "running",
                "progress": 42,
                "detail": "Chi tiết thử nghiệm đủ dài để hiện tooltip và wrap trong bảng trạng thái.",
            }
        }
    )
    qapp.processEvents()
    assert table.item(0, 2).toolTip()


def test_auto_speed_profile_boosts_tts_settings(window, qapp):
    window.tts_parallelism_input.setValue(2)
    window.tts_batch_lines_input.setValue(1)
    window.auto_speed_box.setCurrentIndex(window.auto_speed_box.findData("max"))
    qapp.processEvents()

    parallelism, batch_lines = window._effective_auto_tts_settings()
    assert parallelism > 2 or batch_lines > 1
    assert "TTS" in window.auto_speed_hint_label.text()


def test_legacy_window_hides_unstable_choices(window):
    assert "tiny" not in _combo_texts(window.asr_model_box)
    assert "tiny" not in _combo_texts(window.asr_model_input)
    assert window.tts_parallelism_input.maximum() <= 20
    assert _combo_texts(window.encoder_box) == ["libx264"]
    assert window.auto_speed_box.findText("Tăng tốc tối đa") < 0


def test_log_panel_height_is_capped(window):
    assert window.log_panel.maximumHeight() <= 190
    assert window.log_panel.log_view.maximumHeight() <= 120


def test_ai_translation_controls_are_available(window):
    # KRouter vẫn là một lựa chọn provider, nhưng mặc định quality-first là Groq
    # (xem .env.example và kế hoạch groq-quality-timeout).
    assert window.translation_provider_box.findData("krouter") >= 0
    assert window.ai_base_url_input.text().startswith("https://api.groq.com")
    assert window.ai_model_box.currentText()
    assert window.ai_chunk_size_input.minimum() == 20
    assert window.ai_overlap_input.maximum() == 5
