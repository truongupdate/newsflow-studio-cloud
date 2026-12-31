from __future__ import annotations

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from app.core.ai_video_prompt import PromptGeneratorInput
from app.core.config import ApiSecrets, AppConfig
from app.core.database import AppDatabase
from app.providers.ai_base import AiResponse
from app.providers.local_provider import LocalMockProvider
from app.providers.ninerouter_ai_provider import NineRouterAiProvider
from app.ui.prompt_tab import PRESET_TYPE, PromptTab


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def database(tmp_path):
    return AppDatabase(tmp_path / "prompt_tab.db")


@pytest.fixture
def tab(qapp, database):
    widget = PromptTab(database)
    yield widget
    widget.close()
    qapp.processEvents()


def test_save_prompt_persists_preset_with_metadata(tab, database):
    tab.topic.setText("Deep sea documentary")
    tab.style.setCurrentText("space documentary")
    tab.platform.setCurrentText("YouTube long")
    tab.scene_count.setValue(7)
    tab.output.setPlainText("Scene 01:\nVisual: deep sea")

    tab.save_prompt()

    presets = database.list_presets(PRESET_TYPE)
    assert "Deep sea documentary" in presets
    payload = presets["Deep sea documentary"]
    assert payload["topic"] == "Deep sea documentary"
    assert payload["style"] == "space documentary"
    assert payload["platform"] == "YouTube long"
    assert payload["scene_count"] == 7
    assert payload["prompt"] == "Scene 01:\nVisual: deep sea"


def test_load_prompt_repopulates_form(tab, database):
    database.save_preset(
        "Forest survival",
        PRESET_TYPE,
        {
            "topic": "Forest survival",
            "style": "natural disaster survival",
            "platform": "Facebook",
            "scene_count": 9,
            "language": "Vietnamese",
            "duration_seconds": 120,
            "audience": "survival fans",
            "use_ai": True,
            "prompt": "Scene 01:\nVisual: forest",
        },
    )
    tab._refresh_presets(selected="Forest survival")

    tab.load_prompt()

    assert tab.topic.text() == "Forest survival"
    assert tab.style.currentText() == "natural disaster survival"
    assert tab.platform.currentText() == "Facebook"
    assert tab.scene_count.value() == 9
    assert tab.language.currentText() == "Vietnamese"
    assert tab.duration.value() == 120
    assert tab.audience.text() == "survival fans"
    assert tab.use_ai.isChecked()
    assert tab.output.toPlainText() == "Scene 01:\nVisual: forest"


def test_save_then_load_roundtrip(tab, database):
    tab.topic.setText("Roundtrip topic")
    tab.scene_count.setValue(4)
    tab.output.setPlainText("Scene 01:\nVisual: roundtrip")
    tab.save_prompt()

    tab.topic.setText("changed")
    tab.scene_count.setValue(1)
    tab.output.clear()

    tab._refresh_presets(selected="Roundtrip topic")
    tab.load_prompt()

    assert tab.topic.text() == "Roundtrip topic"
    assert tab.scene_count.value() == 4
    assert tab.output.toPlainText() == "Scene 01:\nVisual: roundtrip"


def test_build_ai_provider_falls_back_to_local_without_key(tab):
    tab.config = AppConfig(ai_provider="gemini", secrets=ApiSecrets(gemini_api_key=""))

    provider = tab._build_ai_provider()

    assert isinstance(provider, LocalMockProvider)


def test_build_ai_provider_supports_online_9router(tab):
    tab.config = AppConfig(
        ai_provider="ai_9router",
        ninerouter_base_url="https://api.trannhatcse.tokyo/v1",
        ninerouter_model="cx/gpt-5.5",
        secrets=ApiSecrets(openai_compatible_api_key="router-key"),
    )

    provider = tab._build_ai_provider()

    assert isinstance(provider, NineRouterAiProvider)
    assert provider.base_url == "https://api.trannhatcse.tokyo/v1"
    assert provider.model == "cx/gpt-5.5"


def test_generate_with_ai_enabled_but_no_key_uses_template(tab):
    tab.config = AppConfig(ai_provider="openai", secrets=ApiSecrets(openai_api_key=""))
    tab.topic.setText("Fallback topic")
    tab.scene_count.setValue(3)
    tab.use_ai.setChecked(True)

    tab.generate()

    expected = tab.generator.generate(PromptGeneratorInput(topic="Fallback topic", scene_count=3))
    output = tab.output.toPlainText()
    assert output == expected
    assert "Scene 01" in output


def test_generate_without_ai_uses_static_template(tab):
    tab.config = AppConfig(ai_provider="gemini", secrets=ApiSecrets(gemini_api_key="key"))
    tab.topic.setText("Static topic")
    tab.scene_count.setValue(2)
    tab.use_ai.setChecked(False)

    tab.generate()

    output = tab.output.toPlainText()
    assert "Scene 01" in output
    assert "Scene 02" in output


def test_ai_error_falls_back_to_template(tab):
    tab.topic.setText("Error topic")
    tab.scene_count.setValue(2)
    data = tab._collect_input()

    tab._on_ai_error("boom", data)

    expected = tab.generator.generate(data)
    assert tab.output.toPlainText() == expected


def test_ai_finished_sets_output(tab):
    tab._set_generating(True)

    tab._on_ai_finished("Scene 01:\nVisual: ai generated")

    assert tab.output.toPlainText() == "Scene 01:\nVisual: ai generated"
    assert tab.buttons["generate"].isEnabled()


class _StubProvider(LocalMockProvider):
    name = "stub"

    def generate(self, request):  # type: ignore[override]
        return AiResponse(text="Scene 01:\nVisual: stub provider output", provider=self.name)


def test_run_ai_generation_uses_provider(tab, qapp):
    tab.topic.setText("Worker topic")
    data = tab._collect_input()

    tab._run_ai_generation(data, _StubProvider())

    for _ in range(200):
        qapp.processEvents()
        if tab._active_worker is None and tab.output.toPlainText():
            break
        time.sleep(0.01)
    assert tab.output.toPlainText() == "Scene 01:\nVisual: stub provider output"


def test_delete_prompt_removes_preset(tab, database):
    tab.topic.setText("To delete")
    tab.output.setPlainText("Scene 01:\nVisual: delete me")
    tab.save_prompt()
    assert "To delete" in database.list_presets(PRESET_TYPE)

    tab._refresh_presets(selected="To delete")
    tab.delete_prompt()

    assert "To delete" not in database.list_presets(PRESET_TYPE)


def test_copy_prompt_sets_clipboard(tab, qapp):
    tab.output.setPlainText("Scene 01:\nVisual: clipboard text")

    tab.copy_prompt()

    assert QApplication.clipboard().text() == "Scene 01:\nVisual: clipboard text"


def test_config_summary_reflects_inputs(tab):
    tab.topic.setText("Summary topic")
    tab.style.setCurrentText("anime recap")
    tab.platform.setCurrentText("Facebook")
    tab.scene_count.setValue(8)
    tab.use_ai.setChecked(True)

    chips = tab.config_summary_bar._chips
    texts = [chip.text() for chip in chips]
    assert "Summary topic" in texts
    assert "anime recap" in texts
    assert "Facebook" in texts
    assert "8 scene" in texts
    assert "AI provider" in texts


def test_config_summary_defaults_when_topic_empty(tab):
    tab.topic.setText("")
    tab.use_ai.setChecked(False)

    texts = [chip.text() for chip in tab.config_summary_bar._chips]
    assert "Chua co chu de" in texts
    assert "Template tinh" in texts


def test_preset_label_includes_metadata(tab, database):
    database.save_preset(
        "Labelled prompt",
        PRESET_TYPE,
        {
            "topic": "Labelled prompt",
            "style": "space documentary",
            "platform": "YouTube long",
            "scene_count": 6,
            "prompt": "Scene 01:\nVisual: labelled",
        },
    )
    tab._refresh_presets(selected="Labelled prompt")

    index = tab.preset_select.findData("Labelled prompt")
    assert index >= 0
    label = tab.preset_select.itemText(index)
    assert "Labelled prompt" in label
    assert "space documentary" in label
    assert "YouTube long" in label
    assert "6 scene" in label
    # data stays the raw preset name so load/delete still resolve correctly
    assert tab.preset_select.itemData(index) == "Labelled prompt"


def test_refresh_button_signal_does_not_break_selection(tab, database):
    database.save_preset(
        "Keep selected",
        PRESET_TYPE,
        {"topic": "Keep selected", "prompt": "Scene 01"},
    )
    # Simulate the button click passing a bool 'checked' arg via the lambda wrapper.
    tab._refresh_presets()
    index = tab.preset_select.findData("Keep selected")
    assert index >= 0


def test_generate_is_blocked_while_worker_active(tab):
    # Pretend an AI worker is already running.
    tab._active_worker = object()
    tab.use_ai.setChecked(True)
    tab.output.setPlainText("existing output")

    tab.generate()

    # Output unchanged because the second run was rejected.
    assert tab.output.toPlainText() == "existing output"
    tab._active_worker = None


def test_save_same_topic_does_not_overwrite_other_preset(tab, database):
    tab.topic.setText("Shared topic")
    tab.output.setPlainText("Scene 01:\nVisual: first version")
    tab.save_prompt()

    # New prompt, same topic, but nothing matching is selected -> must not clobber.
    tab.preset_select.setCurrentIndex(-1)
    tab.output.setPlainText("Scene 01:\nVisual: second version")
    tab.save_prompt()

    presets = database.list_presets(PRESET_TYPE)
    assert "Shared topic" in presets
    assert "Shared topic (2)" in presets
    assert presets["Shared topic"]["prompt"] == "Scene 01:\nVisual: first version"
    assert presets["Shared topic (2)"]["prompt"] == "Scene 01:\nVisual: second version"


def test_save_overwrites_when_matching_preset_selected(tab, database):
    tab.topic.setText("Editable topic")
    tab.output.setPlainText("Scene 01:\nVisual: original")
    tab.save_prompt()

    # The just-saved preset is auto-selected; editing + saving updates in place.
    tab.output.setPlainText("Scene 01:\nVisual: edited")
    tab.save_prompt()

    presets = database.list_presets(PRESET_TYPE)
    assert "Editable topic (2)" not in presets
    assert presets["Editable topic"]["prompt"] == "Scene 01:\nVisual: edited"


def test_unique_preset_name_increments_until_free():
    existing = {"Topic", "Topic (2)", "Topic (3)"}
    assert PromptTab._unique_preset_name("Topic", existing) == "Topic (4)"
    assert PromptTab._unique_preset_name("Fresh", existing) == "Fresh"


def test_load_prompt_tolerates_malformed_numeric_fields(tab, database):
    database.save_preset(
        "Bad numbers",
        PRESET_TYPE,
        {
            "topic": "Bad numbers",
            "duration_seconds": "not-a-number",
            "scene_count": None,
            "prompt": "Scene 01:\nVisual: bad numbers",
        },
    )
    tab._refresh_presets(selected="Bad numbers")

    # Should not raise; widgets keep their current valid values.
    tab.load_prompt()

    assert tab.topic.text() == "Bad numbers"
    assert tab.output.toPlainText() == "Scene 01:\nVisual: bad numbers"


def test_provider_fallback_reason_local(tab):
    tab.config = AppConfig(ai_provider="local")
    assert "local" in tab._provider_fallback_reason().lower()


def test_provider_fallback_reason_custom_without_endpoint(tab):
    tab.config = AppConfig(ai_provider="custom", custom_ai_endpoint="")
    reason = tab._provider_fallback_reason()
    assert "endpoint" in reason.lower()


def test_provider_fallback_reason_gemini_without_key(tab):
    tab.config = AppConfig(ai_provider="gemini", secrets=ApiSecrets(gemini_api_key=""))
    reason = tab._provider_fallback_reason()
    assert "gemini" in reason.lower()


def test_provider_fallback_reason_openai_without_key(tab):
    tab.config = AppConfig(ai_provider="openai", secrets=ApiSecrets(openai_api_key=""))
    reason = tab._provider_fallback_reason()
    assert "openai" in reason.lower()


def test_generate_custom_without_endpoint_logs_clear_reason(tab):
    tab.config = AppConfig(ai_provider="custom", custom_ai_endpoint="")
    tab.topic.setText("Custom topic")
    tab.scene_count.setValue(2)
    tab.use_ai.setChecked(True)
    messages: list[str] = []
    tab.log_requested.connect(messages.append)

    tab.generate()

    assert any("endpoint" in message.lower() for message in messages)
    assert "Scene 01" in tab.output.toPlainText()
