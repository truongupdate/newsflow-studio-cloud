"""Collapsible, pinnable Settings Panel for the Video Studio (Req 3, 4).

File: app/ui/widgets/settings_panel.py
Purpose: A self-contained settings panel hosting only the video-creation
    settings the render backend actually honors (no AI): Video (ratio,
    resolution, fps), Voice (local NGHI-TTS engine + voice + speed), Template
    layout, Visuals (Ken Burns, watermark, lower-third, background music), and
    Render (FFmpeg preset, bitrate). The panel supports Expand/Collapse and
    Pin/Unpin, emits ``setting_changed(key, value)`` whenever a control changes,
    and exposes :meth:`values`/:meth:`set_values` so the composition root can
    persist/restore section values and panel state via ``SettingsManager``.
    Persistence keys are namespaced ``studio.<section>.<control>`` and the panel
    state under ``studio.panel.{pinned,expanded}`` (no schema change — the
    settings table already stores arbitrary keys).
Author: NewsFlow AI Team — Video Studio stream
Date: 2026-06-01
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app_newsflow_legacy.core.i18n import tr
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.voice_catalog import ALLOWED_VOICE_IDS
from app.ui.voice_presets import build_voice_choices
from app_newsflow_legacy.ui.widgets.settings_sections import (
    STUDIO_SECTIONS as _STUDIO_SECTIONS,
)

logger = get_logger(__name__)

__all__ = [
    "DEFAULT_NGHITTS_VOICE_CHOICES",
    "SECTION_SPECS",
    "SETTINGS_TAB_SPECS",
    "VOICE_CHOICES",
    "VOICE_PROVIDER_CHOICES",
    "VOICE_PROVIDER_LABELS",
    "ControlSpec",
    "SectionSpec",
    "SettingsPanel",
]


@dataclass(frozen=True)
class ControlSpec:
    """A single settings control within a section.

    Attributes:
        key: The control key, unique within its section (e.g. ``"ratio"``).
        label: Human-readable control label.
        kind: ``"choice"`` (dropdown) or ``"toggle"`` (checkbox).
        options: Allowed values for a ``"choice"`` control (first is default).
        default: Default value for a ``"toggle"`` control.
    """

    key: str
    label: str
    kind: str = "choice"
    options: tuple[str, ...] = ()
    default: object = False
    minimum: float = 0.0
    maximum: float = 100.0
    step: float = 1.0


@dataclass(frozen=True)
class SectionSpec:
    """A settings section grouping related controls.

    Attributes:
        key: Section key used in the persistence namespace (e.g. ``"video"``).
        title: Human-readable section title.
        controls: The controls in display order.
    """

    key: str
    title: str
    controls: tuple[ControlSpec, ...] = field(default_factory=tuple)

@dataclass(frozen=True)
class SettingsTabSpec:
    """A top-level settings tab grouping related section cards."""

    key: str
    title: str
    section_keys: tuple[str, ...]


# Fallback NGHI-TTS voice catalog. Values are real Piper model ids, not
# presentation-only region labels. The composition root replaces this at runtime
# with the configured model directory when available.
DEFAULT_NGHITTS_VOICE_CHOICES: tuple[str, ...] = (
    *ALLOWED_VOICE_IDS,
)
VOICE_CHOICES: tuple[str, ...] = DEFAULT_NGHITTS_VOICE_CHOICES
VOICE_PROVIDER_CHOICES: tuple[str, ...] = (
    "nghitts",
    "omnivoice",
    "edge",
    "fpt",
    "elevenlabs",
    "melo",
    "piper",
)
VOICE_PROVIDER_LABELS: dict[str, str] = {
    "nghitts": "NGHI-TTS (Local)",
    "omnivoice": "OmniVoice clone/custom",
    "edge": "Edge TTS",
    "fpt": "FPT.AI",
    "elevenlabs": "ElevenLabs",
    "melo": "MeloTTS Vietnamese",
    "piper": "Piper TTS",
}


# Settings sections that map 1:1 to what the MoviePy/FFmpeg render backend
# actually does (no AI). Every control here corresponds to a real capability of
# ``RenderSpec``/``CompositionPlan`` and the local NGHI-TTS engine: output size
# and fps, the local voice + speed, the four template layouts, the optional
# composited layers (Ken Burns, watermark, background music), and the H.264
# encode knobs. Choice options list the default first; toggles default to off
# unless noted.
SECTION_SPECS: tuple[SectionSpec, ...] = (
    SectionSpec(
        "video",
        "Video",
        (
            ControlSpec("ratio", "Ratio", "choice", ("9:16", "16:9", "1:1")),
            ControlSpec(
                "resolution",
                "Resolution",
                "choice",
                ("720x1280", "1080x1920", "1440x2560"),
            ),
            ControlSpec("fps", "FPS", "choice", ("30", "24", "60")),
        ),
    ),
    SectionSpec(
        "voice",
        "Voice (NGHI-TTS)",
        (
            ControlSpec(
                "provider",
                "Engine",
                "choice",
                VOICE_PROVIDER_CHOICES,
            ),
            ControlSpec(
                "voice",
                "Voice",
                "choice",
                VOICE_CHOICES,
            ),
            ControlSpec("speed", "Speed", "choice", ("1.0", "0.75", "1.25", "1.5")),
        ),
    ),
    SectionSpec(
        "template",
        "Template",
        (
            ControlSpec(
                "template",
                "Layout",
                "choice",
                ("breaking_news", "tiktok_news", "modern_news", "fast_news"),
            ),
        ),
    ),
    SectionSpec(
        "visuals",
        "Visuals",
        (
            ControlSpec("ken_burns", "Ken Burns Motion", "toggle", default=True),
            ControlSpec("watermark", "Watermark Logo", "toggle", default=True),
            ControlSpec("lower_third", "Lower-third (source + time)", "toggle", default=True),
            ControlSpec("karaoke_captions", "Karaoke Captions", "toggle", default=False),
            ControlSpec("news_banner", "News Banner (headline)", "toggle", default=False),
            ControlSpec("progress_bar", "Progress Bar", "toggle", default=True),
            ControlSpec("number_popups", "Number Popups", "toggle", default=False),
            ControlSpec("background_music", "Background Music", "toggle"),
        ),
    ),
    SectionSpec(
        "render",
        "Render",
        (
            ControlSpec(
                "ffmpeg_preset",
                "FFmpeg Preset",
                "choice",
                ("medium", "ultrafast", "fast", "slow"),
            ),
            ControlSpec("bitrate", "Bitrate", "choice", ("4M", "8M", "12M", "16M")),
        ),
    ),
)

def _to_panel_control(control: object) -> ControlSpec:
    """Convert the shared Studio section control into this widget's local spec."""
    kind = control.kind  # type: ignore[attr-defined]
    kind_value = str(getattr(kind, "value", kind))
    return ControlSpec(
        key=str(control.key),  # type: ignore[attr-defined]
        label=str(control.label),  # type: ignore[attr-defined]
        kind=kind_value,
        options=tuple(str(option) for option in control.options),  # type: ignore[attr-defined]
        default=control.default,  # type: ignore[attr-defined]
        minimum=float(control.minimum),  # type: ignore[attr-defined]
        maximum=float(control.maximum),  # type: ignore[attr-defined]
        step=float(control.step),  # type: ignore[attr-defined]
    )

def _studio_sections() -> tuple[SectionSpec, ...]:
    """Return the Video Studio sections, pinned to local NGHI-TTS voice."""
    sections: list[SectionSpec] = []
    for section in _STUDIO_SECTIONS:
        controls: list[ControlSpec] = []
        for shared in section.controls:
            control = _to_panel_control(shared)
            if section.key == "voice" and control.key == "provider":
                control = ControlSpec(
                    control.key,
                    control.label,
                    "choice",
                    VOICE_PROVIDER_CHOICES,
                )
            elif section.key == "voice" and control.key == "voice":
                control = ControlSpec(control.key, control.label, "choice", VOICE_CHOICES)
            controls.append(control)
        sections.append(SectionSpec(section.key, section.title, tuple(controls)))
    return tuple(sections)

SECTION_SPECS = _studio_sections()

SETTINGS_TAB_SPECS: tuple[SettingsTabSpec, ...] = (
    SettingsTabSpec("setup", "Setup", ("video", "voice", "render")),
    SettingsTabSpec(
        "content",
        "AI Video Editing",
        ("script", "image", "thumbnail", "edit", "motion", "pipeline"),
    ),
    SettingsTabSpec("overlays", "Text & Overlay", ("subtitle", "overlay")),
)

_LEGACY_VISUAL_TOGGLES: tuple[tuple[str, bool], ...] = (
    ("ken_burns", True),
    ("watermark", True),
    ("lower_third", True),
    ("karaoke_captions", False),
    ("news_banner", False),
    ("progress_bar", True),
    ("number_popups", False),
    ("background_music", False),
)


_MEDIA_FORWARD_VISUAL_DEFAULTS = {
    'karaoke_captions': False,
    'news_banner': False,
    'progress_bar': False,
    'number_popups': False,
}

_LEGACY_VISUAL_TOGGLES = tuple(
    (name, _MEDIA_FORWARD_VISUAL_DEFAULTS.get(name, default))
    for name, default in _LEGACY_VISUAL_TOGGLES
)

class SettingsPanel(QWidget):
    """A collapsible, pinnable panel of the render settings sections (Req 3, 4).

    Emits :attr:`setting_changed` as ``(key, value)`` whenever any control
    changes, where ``key`` is the namespaced ``studio.<section>.<control>`` form.
    Panel state changes (expand/collapse, pin/unpin) emit :attr:`state_changed`
    as ``(state_key, bool)`` for ``"studio.panel.expanded"`` /
    ``"studio.panel.pinned"``.
    """

    #: Emitted as ``(namespaced_key, value)`` when a control changes.
    setting_changed = Signal(str, object)
    #: Emitted as ``(state_key, bool)`` when panel state changes.
    state_changed = Signal(str, bool)
    #: Emitted when the operator explicitly saves the panel values.
    save_requested = Signal()

    KEY_PREFIX = "studio"
    STATE_EXPANDED = "studio.panel.expanded"
    STATE_PINNED = "studio.panel.pinned"
    # The master "use AI" switch gates every control below it in the AI tab.
    AI_MASTER_KEY = "studio.edit.ai_features_enabled"
    AI_GATED_TAB = "content"
    AI_LOCKED_OPACITY = 0.48

    # Width the panel shrinks to when collapsed (just enough for the expander).
    COLLAPSED_WIDTH = 44

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        show_state_controls: bool = True,
    ) -> None:
        """Build the settings panel and its grouped section tabs.

        Args:
            parent: Optional parent widget.
            show_state_controls: Whether Collapse/Pin controls are shown.
        """
        super().__init__(parent)
        self._show_state_controls = show_state_controls
        self._choice_controls: dict[str, QComboBox] = {}
        self._toggle_controls: dict[str, QCheckBox] = {}
        self._text_controls: dict[str, QLineEdit] = {}
        self._multiline_controls: dict[str, QTextEdit] = {}
        self._int_controls: dict[str, QSpinBox] = {}
        self._float_controls: dict[str, QDoubleSpinBox] = {}
        self._section_specs: dict[str, SectionSpec] = {}
        self._section_labels: dict[str, QLabel] = {}
        self._section_widgets: dict[str, QFrame] = {}
        self._tab_specs: dict[str, SettingsTabSpec] = {}
        self._tab_pages: dict[str, QWidget] = {}
        self._control_specs: dict[str, ControlSpec] = {}
        self._control_labels: dict[str, QLabel | QCheckBox] = {}
        self._value_keys: set[str] = set()
        self._nghitts_voice_choices: tuple[str, ...] = tuple(VOICE_CHOICES)
        self._expanded = True
        self._pinned = True
        # Width constraints captured the first time the panel is collapsed so
        # they can be restored verbatim on expand (the host sets a minimum).
        self._expanded_min_width: int | None = None
        self._expanded_max_width: int | None = None
        self._build_ui()
        self._refresh_voice_choices_for_provider(emit=False)

    # --- Construction --------------------------------------------------------

    def _build_ui(self) -> None:
        """Construct the header controls and tabbed section body."""
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        header = QHBoxLayout()
        self.title_label = QLabel(tr("video_studio.settings_panel"))
        self.title_label.setObjectName("PanelTitle")
        self.save_button = QPushButton(tr("video_studio.save_settings"))
        self.save_button.setObjectName("Primary")
        self.toggle_button = QPushButton(tr("video_studio.collapse"))
        self.toggle_button.setCheckable(True)
        self.toggle_button.setChecked(True)
        self.pin_button = QPushButton(tr("video_studio.unpin"))
        self.pin_button.setCheckable(True)
        self.pin_button.setChecked(True)
        self.toggle_button.setVisible(self._show_state_controls)
        self.pin_button.setVisible(self._show_state_controls)
        header.addWidget(self.title_label)
        header.addStretch(1)
        header.addWidget(self.save_button)
        header.addWidget(self.toggle_button)
        header.addWidget(self.pin_button)
        outer.addLayout(header)

        self.section_tabs = QTabWidget()
        self.section_tabs.setDocumentMode(True)
        sections_by_key = {section.key: section for section in SECTION_SPECS}
        for tab in SETTINGS_TAB_SPECS:
            tab_page = self._build_tab_page(tab, sections_by_key)
            self.section_tabs.addTab(tab_page, self._tab_title(tab))
        outer.addWidget(self.section_tabs, 1)

        self.save_button.clicked.connect(self.save_requested)
        self.toggle_button.toggled.connect(self._on_toggle)
        self.pin_button.toggled.connect(self._on_pin)
        self._install_legacy_visual_toggles()
        master_toggle = self._toggle_controls.get(self.AI_MASTER_KEY)
        if master_toggle is not None:
            master_toggle.toggled.connect(
                lambda _checked: self._refresh_ai_edit_gating()
            )
        self._refresh_ai_edit_gating()

    def _build_tab_page(
        self,
        tab: SettingsTabSpec,
        sections_by_key: dict[str, SectionSpec],
    ) -> QWidget:
        """Build one tab page containing related section cards."""
        self._tab_specs[tab.key] = tab
        page = QWidget()
        self._tab_pages[tab.key] = page
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(0)

        scroll = QScrollArea(page)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(10, 10, 10, 10)
        content_layout.setSpacing(10)
        if tab.key == self.AI_GATED_TAB:
            content_layout.addWidget(
                self._build_ai_master_card(sections_by_key["edit"])
            )
        for section_key in tab.section_keys:
            content_layout.addWidget(self._build_section(sections_by_key[section_key]))
        content_layout.addStretch(1)
        scroll.setWidget(content)
        page_layout.addWidget(scroll, 1)
        return page

    def _build_ai_master_card(self, edit_section: SectionSpec) -> QFrame:
        """Build the top-level AI mode switch card for the AI settings tab."""
        group = QFrame()
        group.setObjectName("Surface")
        layout = QVBoxLayout(group)
        layout.setContentsMargins(14, 12, 14, 14)
        layout.setSpacing(8)
        master = next(
            (
                control
                for control in edit_section.controls
                if control.key == "ai_features_enabled"
            ),
            None,
        )
        if master is None:  # Defensive fallback: no toggle means no gated UI.
            return group
        self._value_keys.add(self.AI_MASTER_KEY)
        self._control_specs[self.AI_MASTER_KEY] = master
        toggle = self._build_toggle(self.AI_MASTER_KEY, master)
        toggle.setObjectName("AiMasterToggle")
        layout.addWidget(toggle)
        return group

    def _build_section(self, section: SectionSpec) -> QFrame:
        """Build one section group with its controls."""
        self._section_specs[section.key] = section
        group = QFrame()
        group.setObjectName("Surface")
        self._section_widgets[section.key] = group
        layout = QVBoxLayout(group)
        layout.setContentsMargins(14, 12, 14, 14)
        layout.setSpacing(8)
        heading = QLabel(self._section_title(section))
        heading.setObjectName("CardTitle")
        self._section_labels[section.key] = heading
        layout.addWidget(heading)

        for control in section.controls:
            namespaced = f"{self.KEY_PREFIX}.{section.key}.{control.key}"
            if namespaced == self.AI_MASTER_KEY:
                continue
            self._value_keys.add(namespaced)
            self._control_specs[namespaced] = control
            if control.kind in {"toggle", "bool"}:
                layout.addWidget(self._build_toggle(namespaced, control))
            elif control.kind == "choice":
                layout.addLayout(self._build_choice(namespaced, control))
            elif control.kind == "text":
                layout.addLayout(self._build_text(namespaced, control))
            elif control.kind == "multiline":
                layout.addLayout(self._build_multiline(namespaced, control))
            elif control.kind == "int":
                layout.addLayout(self._build_int(namespaced, control))
            elif control.kind == "float":
                layout.addLayout(self._build_float(namespaced, control))
        return group

    def _build_choice(self, key: str, control: ControlSpec) -> QHBoxLayout:
        """Build a labeled dropdown control."""
        row = QHBoxLayout()
        label = QLabel(self._control_label_text(key, control))
        label.setMinimumWidth(96)
        self._control_labels[key] = label
        row.addWidget(label)
        combo = QComboBox()
        combo.setToolTip(label.text())
        for option in control.options:
            combo.addItem(self._choice_option_text(key, option), option)
        combo.currentIndexChanged.connect(
            lambda _idx, k=key, widget=combo: self.setting_changed.emit(
                k, self._combo_value(widget)
            )
        )
        if key == "studio.voice.provider":
            combo.currentIndexChanged.connect(
                lambda _idx: self._refresh_voice_choices_for_provider()
            )
        self._choice_controls[key] = combo
        row.addWidget(combo, 1)
        return row

    def _build_toggle(self, key: str, control: ControlSpec) -> QCheckBox:
        """Build a checkbox toggle control."""
        box = QCheckBox(self._control_label_text(key, control))
        box.setToolTip(box.text())
        box.setMinimumWidth(180)
        box.setChecked(bool(control.default))
        box.toggled.connect(lambda value, k=key: self.setting_changed.emit(k, bool(value)))
        self._toggle_controls[key] = box
        self._control_labels[key] = box
        return box

    def _build_text(self, key: str, control: ControlSpec) -> QHBoxLayout:
        """Build a single-line text control."""
        row = self._labeled_row(key, control)
        edit = QLineEdit()
        edit.setText(str(control.default or ""))
        edit.textChanged.connect(lambda value, k=key: self.setting_changed.emit(k, value))
        self._text_controls[key] = edit
        row.addWidget(edit, 1)
        return row

    def _build_multiline(self, key: str, control: ControlSpec) -> QHBoxLayout:
        """Build a multi-line text control."""
        row = self._labeled_row(key, control)
        edit = QTextEdit()
        edit.setPlaceholderText(self._placeholder_text(key))
        edit.setPlainText(str(control.default or ""))
        edit.textChanged.connect(
            lambda k=key, widget=edit: self.setting_changed.emit(k, widget.toPlainText())
        )
        self._multiline_controls[key] = edit
        row.addWidget(edit, 1)
        return row

    def _build_int(self, key: str, control: ControlSpec) -> QHBoxLayout:
        """Build an integer spinbox control."""
        row = self._labeled_row(key, control)
        box = QSpinBox()
        box.setRange(int(control.minimum), int(control.maximum))
        box.setSingleStep(max(1, int(control.step)))
        box.setValue(int(control.default or control.minimum))
        box.valueChanged.connect(lambda value, k=key: self.setting_changed.emit(k, value))
        self._int_controls[key] = box
        row.addWidget(box, 1)
        return row

    def _build_float(self, key: str, control: ControlSpec) -> QHBoxLayout:
        """Build a float spinbox control."""
        row = self._labeled_row(key, control)
        box = QDoubleSpinBox()
        box.setRange(float(control.minimum), float(control.maximum))
        box.setSingleStep(float(control.step))
        box.setValue(float(control.default or control.minimum))
        box.valueChanged.connect(lambda value, k=key: self.setting_changed.emit(k, value))
        self._float_controls[key] = box
        row.addWidget(box, 1)
        return row

    def _labeled_row(self, key: str, control: ControlSpec) -> QHBoxLayout:
        """Return a row with a fixed-width label."""
        row = QHBoxLayout()
        label = QLabel(self._control_label_text(key, control))
        label.setMinimumWidth(96)
        self._control_labels[key] = label
        row.addWidget(label)
        return row

    def _install_legacy_visual_toggles(self) -> None:
        """Keep old overlay toggle keys available for VideoStudio compatibility."""
        for name, default in _LEGACY_VISUAL_TOGGLES:
            key = f"studio.visuals.{name}"
            self._value_keys.add(key)
            if key in self._toggle_controls:
                continue
            box = QCheckBox(name.replace("_", " "), self)
            box.hide()
            box.setChecked(default)
            box.toggled.connect(lambda value, k=key: self.setting_changed.emit(k, bool(value)))
            self._toggle_controls[key] = box

    def _section_title(self, section: SectionSpec) -> str:
        """Return the localized section title with a spec-label fallback."""
        return self._translate_or_default(
            f"studio_settings.{section.key}.title", section.title
        )

    def _tab_title(self, tab: SettingsTabSpec) -> str:
        """Return the localized top-level tab title with fallback."""
        return self._translate_or_default(
            f"studio_settings.tabs.{tab.key}", tab.title
        )

    def _control_label_text(self, key: str, control: ControlSpec) -> str:
        """Return the localized control label with a spec-label fallback."""
        parts = key.split(".")
        if len(parts) != 3 or parts[0] != self.KEY_PREFIX:
            return control.label
        return self._translate_or_default(
            f"studio_settings.{parts[1]}.{parts[2]}", control.label
        )

    def _choice_option_text(self, key: str, option: object) -> str:
        """Return the localized display text for a choice option."""
        text = str(option)
        if key == "studio.voice.provider":
            return VOICE_PROVIDER_LABELS.get(text, text)
        parts = key.split(".")
        slug = _option_slug(text)
        if len(parts) == 3 and parts[0] == self.KEY_PREFIX:
            specific = tr(
                f"studio_settings.{parts[1]}.{parts[2]}_options.{slug}"
            )
            if not specific.startswith("studio_settings."):
                return specific
        return self._translate_or_default(f"studio_settings.options.{slug}", text)

    def _placeholder_text(self, key: str) -> str:
        """Return localized helper text for text editors that need guidance."""
        return self._translate_or_default(f"studio_settings.placeholders.{key}", "")

    @staticmethod
    def _combo_value(combo: QComboBox) -> object:
        """Return a combo's canonical data value, falling back to display text."""
        data = combo.currentData()
        return combo.currentText() if data is None else data

    def _voice_items_for_provider(self, provider: str) -> list[tuple[str, str]]:
        """Return ``(label, value)`` voice choices for the selected TTS provider."""
        provider_code = str(provider or "nghitts").strip() or "nghitts"
        if provider_code == "nghitts":
            return [(voice, voice) for voice in self._nghitts_voice_choices]
        choices = build_voice_choices(provider=provider_code)
        if choices:
            return [(label, value) for label, value in choices]
        if provider_code == "omnivoice":
            return [("[OmniVoice clone] Auto voice", "omnivoice:auto")]
        return []

    def _refresh_voice_choices_for_provider(
        self,
        *,
        selected: object | None = None,
        emit: bool = True,
    ) -> None:
        """Keep the voice dropdown scoped to the currently selected provider."""
        provider_combo = self._choice_controls.get("studio.voice.provider")
        voice_combo = self._choice_controls.get("studio.voice.voice")
        if provider_combo is None or voice_combo is None:
            return
        provider = str(self._combo_value(provider_combo) or "nghitts")
        current = str(
            selected
            if selected not in {None, ""}
            else self._combo_value(voice_combo) or ""
        )
        items = self._voice_items_for_provider(provider)
        previous = str(self._combo_value(voice_combo) or "")
        blocked = voice_combo.blockSignals(True)
        voice_combo.clear()
        for label, value in items:
            voice_combo.addItem(label, value)
        target = voice_combo.findData(current)
        if target < 0 and items:
            target = 0
        if target >= 0:
            voice_combo.setCurrentIndex(target)
        voice_combo.setEnabled(bool(items))
        voice_combo.blockSignals(blocked)
        new_value = str(self._combo_value(voice_combo) or "")
        if emit and new_value != previous:
            self.setting_changed.emit("studio.voice.voice", new_value)

    @staticmethod
    def _translate_or_default(key: str, default: str) -> str:
        """Translate ``key`` but keep ``default`` when no locale entry exists."""
        translated = tr(key)
        return default if translated == key else translated

    def section_label(self, section_key: str) -> QLabel:
        """Return a section title label by stable section key."""
        return self._section_labels[section_key]

    def section_widget(self, section_key: str) -> QFrame:
        """Return a section container by stable section key."""
        return self._section_widgets[section_key]

    def tab_label(self, tab_key: str) -> str:
        """Return the current display label for a grouped settings tab."""
        return self._tab_title(self._tab_specs[tab_key])

    def tab_sections(self, tab_key: str) -> tuple[str, ...]:
        """Return section keys grouped under a top-level settings tab."""
        return self._tab_specs[tab_key].section_keys

    def control_label(self, key: str) -> QLabel | QCheckBox:
        """Return a control label widget by namespaced settings key."""
        return self._control_labels[key]

    def retranslate_ui(self) -> None:
        """Update panel header, section titles, and control labels."""
        self.title_label.setText(tr("video_studio.settings_panel"))
        self.save_button.setText(tr("video_studio.save_settings"))
        self.toggle_button.setText(
            tr("video_studio.collapse") if self._expanded else "»"
        )
        self.pin_button.setText(
            tr("video_studio.unpin") if self._pinned else tr("video_studio.pin")
        )
        for key, label in self._section_labels.items():
            section = self._section_specs[key]
            title = self._section_title(section)
            label.setText(title)
        for key, tab in self._tab_specs.items():
            page = self._tab_pages.get(key)
            if page is None:
                continue
            tab_index = self.section_tabs.indexOf(page)
            if tab_index >= 0:
                self.section_tabs.setTabText(tab_index, self._tab_title(tab))
        for key, label in self._control_labels.items():
            control = self._control_specs.get(key)
            if control is None:
                continue
            text = self._control_label_text(key, control)
            label.setText(text)
            label.setToolTip(text)
            combo = self._choice_controls.get(key)
            if combo is not None:
                combo.setToolTip(text)
                self._retranslate_choice_options(key, combo)
            multiline = self._multiline_controls.get(key)
            if multiline is not None:
                multiline.setPlaceholderText(self._placeholder_text(key))

    def _retranslate_choice_options(self, key: str, combo: QComboBox) -> None:
        """Refresh a combo's visible option labels without changing values."""
        blocked = combo.blockSignals(True)
        current = self._combo_value(combo)
        for index in range(combo.count()):
            value = combo.itemData(index)
            if value is None:
                value = combo.itemText(index)
                combo.setItemData(index, value)
            combo.setItemText(index, self._choice_option_text(key, value))
        target = combo.findData(current)
        if target >= 0:
            combo.setCurrentIndex(target)
        combo.blockSignals(blocked)

    # --- State ---------------------------------------------------------------

    def _on_toggle(self, expanded: bool) -> None:
        """Show/hide the section body and persist the expanded state.

        Collapsing also shrinks the whole panel to a thin strip so the splitter
        reclaims the freed horizontal space instead of leaving an empty column;
        expanding restores the host-provided width constraints. In the collapsed
        strip the title and Pin button are hidden and the toggle becomes a thin
        chevron that still reopens the panel.
        """
        self._expanded = expanded
        self.section_tabs.setVisible(True if not self._show_state_controls else expanded)
        if not self._show_state_controls:
            self.state_changed.emit(self.STATE_EXPANDED, expanded)
            return
        if expanded:
            self.title_label.setVisible(True)
            self.save_button.setVisible(True)
            self.pin_button.setVisible(True)
            self.toggle_button.setText(tr("video_studio.collapse"))
            self._restore_expanded_width()
        else:
            self._collapse_width()
            self.title_label.setVisible(False)
            self.save_button.setVisible(False)
            self.pin_button.setVisible(False)
            self.toggle_button.setText("»")
        self.state_changed.emit(self.STATE_EXPANDED, expanded)

    def _collapse_width(self) -> None:
        """Shrink the panel to a thin strip, remembering the expanded widths."""
        if self._expanded_min_width is None:
            self._expanded_min_width = self.minimumWidth()
            self._expanded_max_width = self.maximumWidth()
        self.setMinimumWidth(0)
        self.setMaximumWidth(self.COLLAPSED_WIDTH)

    def _restore_expanded_width(self) -> None:
        """Restore the width constraints captured before collapsing."""
        self.setMaximumWidth(
            self._expanded_max_width
            if self._expanded_max_width is not None
            else 16777215
        )
        if self._expanded_min_width is not None:
            self.setMinimumWidth(self._expanded_min_width)

    def _on_pin(self, pinned: bool) -> None:
        """Update the pin state and persist it."""
        self._pinned = pinned
        self.pin_button.setText(
            tr("video_studio.unpin") if pinned else tr("video_studio.pin")
        )
        self.state_changed.emit(self.STATE_PINNED, pinned)

    @property
    def is_expanded(self) -> bool:
        """Return whether the section body is currently expanded."""
        return self._expanded

    @property
    def is_pinned(self) -> bool:
        """Return whether the panel is currently pinned."""
        return self._pinned

    def set_expanded(self, expanded: bool) -> None:
        """Set the expanded state programmatically (e.g. restoring on load)."""
        self.toggle_button.setChecked(expanded)

    def set_pinned(self, pinned: bool) -> None:
        """Set the pinned state programmatically (e.g. restoring on load)."""
        self.pin_button.setChecked(pinned)

    # --- Values --------------------------------------------------------------

    def values(self) -> dict[str, object]:
        """Return all current control values keyed by namespaced key.

        Returns:
            A mapping of ``studio.<section>.<control>`` to the current value
            (string for choices, bool for toggles).
        """
        result: dict[str, object] = {}
        for key in self._value_keys:
            if key in self._choice_controls:
                result[key] = self._combo_value(self._choice_controls[key])
            elif key in self._toggle_controls:
                result[key] = self._toggle_controls[key].isChecked()
            elif key in self._text_controls:
                result[key] = self._text_controls[key].text()
            elif key in self._multiline_controls:
                result[key] = self._multiline_controls[key].toPlainText()
            elif key in self._int_controls:
                result[key] = self._int_controls[key].value()
            elif key in self._float_controls:
                result[key] = self._float_controls[key].value()
        return result

    def set_voice_choices(
        self, voices: list[str] | tuple[str, ...], *, selected: str | None = None
    ) -> None:
        """Replace the NGHI-TTS voice dropdown with discovered model ids."""
        clean = tuple(
            dict.fromkeys(str(voice).strip() for voice in voices if str(voice).strip())
        )
        if not clean:
            return
        self._nghitts_voice_choices = clean
        provider_combo = self._choice_controls.get("studio.voice.provider")
        provider = str(self._combo_value(provider_combo) if provider_combo else "nghitts")
        if provider == "nghitts":
            self._refresh_voice_choices_for_provider(selected=selected, emit=False)

    def set_values(self, values: dict[str, object]) -> None:
        """Restore control values from a persisted mapping.

        Unknown keys are ignored; missing keys keep their defaults. Signals are
        blocked during restore so loading does not re-trigger persistence.

        Args:
            values: A mapping of namespaced keys to values.
        """
        for key, value in values.items():
            combo = self._choice_controls.get(key)
            if combo is not None:
                blocked = combo.blockSignals(True)
                index = combo.findData(str(value))
                if index < 0:
                    index = combo.findText(str(value))
                if index >= 0:
                    combo.setCurrentIndex(index)
                combo.blockSignals(blocked)
                continue
            box = self._toggle_controls.get(key)
            if box is not None:
                blocked = box.blockSignals(True)
                box.setChecked(_coerce_bool(value))
                box.blockSignals(blocked)
                continue
            text = self._text_controls.get(key)
            if text is not None:
                blocked = text.blockSignals(True)
                text.setText(str(value))
                text.blockSignals(blocked)
                continue
            multiline = self._multiline_controls.get(key)
            if multiline is not None:
                blocked = multiline.blockSignals(True)
                multiline.setPlainText(str(value))
                multiline.blockSignals(blocked)
                continue
            int_box = self._int_controls.get(key)
            if int_box is not None:
                blocked = int_box.blockSignals(True)
                int_box.setValue(int(value))
                int_box.blockSignals(blocked)
                continue
            float_box = self._float_controls.get(key)
            if float_box is not None:
                blocked = float_box.blockSignals(True)
                float_box.setValue(float(value))
                float_box.blockSignals(blocked)
        self._refresh_voice_choices_for_provider(
            selected=values.get("studio.voice.voice"),
            emit=False,
        )
        self._refresh_ai_edit_gating()

    def _refresh_ai_edit_gating(self) -> None:
        """Enable AI-tab controls only while the master "use AI" switch is on.

        The master toggle (:attr:`AI_MASTER_KEY`) is rendered above the content
        tab sections and always stays interactive so the user can re-enable AI.
        Every section below it in :attr:`AI_GATED_TAB` is disabled when the
        switch is off, which also dims labels and prevents child controls from
        being clicked.
        """
        master = self._toggle_controls.get(self.AI_MASTER_KEY)
        enabled = True if master is None else master.isChecked()
        tab = self._tab_specs.get(self.AI_GATED_TAB)
        section_keys = tab.section_keys if tab is not None else ()
        for section_key in section_keys:
            widget = self._section_widgets.get(section_key)
            if widget is not None:
                widget.setEnabled(enabled)
                self._set_ai_locked_visual(widget, locked=not enabled)

    def _set_ai_locked_visual(self, widget: QWidget, *, locked: bool) -> None:
        """Apply a clear dimmed visual state to AI settings while locked."""
        widget.setProperty("aiLocked", locked)
        if locked:
            effect = QGraphicsOpacityEffect(widget)
            effect.setOpacity(self.AI_LOCKED_OPACITY)
            widget.setGraphicsEffect(effect)
        else:
            widget.setGraphicsEffect(None)

def _coerce_bool(value: object) -> bool:
    """Return a permissive boolean for persisted settings values."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _option_slug(value: str) -> str:
    """Convert a choice option label into a stable locale key suffix."""
    return re.sub(r"[^a-z0-9]+", "_", value.strip().lower()).strip("_")
