"""Video Studio settings sections specification.

File: app/ui/widgets/settings_sections.py
Purpose: Declaratively describe the nine Video Studio settings sections (Video,
    Script, Voice, Image, Video AI, Subtitle, Thumbnail, Render, Auto Pipeline)
    and their controls. Keeping this data separate from the widget code lets the
    panel build itself from a single source of truth and keeps persistence keys
    stable and namespaced (``studio.<section>.<control>``).
Author: NewsFlow AI Team — Video Studio stream
Date: 2026-06-01
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from app_newsflow_legacy.services.render_service import (
    BODY_SUBTITLE_FONT_SIZE,
    BODY_SUBTITLE_MAX_LINES,
    BODY_SUBTITLE_STROKE_WIDTH,
)

__all__ = [
    "STUDIO_SECTIONS",
    "ControlKind",
    "ControlSpec",
    "SectionSpec",
    "setting_key",
]


class ControlKind(StrEnum):
    """The widget kind used to edit a setting."""

    CHOICE = "choice"
    TEXT = "text"
    MULTILINE = "multiline"
    INT = "int"
    FLOAT = "float"
    BOOL = "bool"


@dataclass(frozen=True)
class ControlSpec:
    """A single editable control within a section.

    Attributes:
        key: Stable control identifier (snake_case), unique within its section.
        label: Human-readable label shown beside the control.
        kind: The control widget kind.
        options: Allowed values for ``CHOICE`` controls (first is the default).
        default: Default value for non-choice controls.
        minimum: Lower bound for numeric controls.
        maximum: Upper bound for numeric controls.
        step: Step size for numeric controls.
    """

    key: str
    label: str
    kind: ControlKind
    options: tuple[str, ...] = ()
    default: object = None
    minimum: float = 0.0
    maximum: float = 100.0
    step: float = 1.0


@dataclass(frozen=True)
class SectionSpec:
    """A titled group of controls.

    Attributes:
        key: Stable section identifier (snake_case).
        title: Human-readable section title.
        controls: Ordered controls in the section.
    """

    key: str
    title: str
    controls: tuple[ControlSpec, ...] = field(default_factory=tuple)


def setting_key(section_key: str, control_key: str) -> str:
    """Return the namespaced persistence key for a control.

    Args:
        section_key: The section's stable key.
        control_key: The control's stable key.

    Returns:
        A dotted key like ``studio.video.ratio``.
    """
    return f"studio.{section_key}.{control_key}"


# The Video Studio sections. Choice options list the default first.
STUDIO_SECTIONS: tuple[SectionSpec, ...] = (
    SectionSpec(
        key="video",
        title="Video Settings",
        controls=(
            ControlSpec('style_preset', 'Style Preset', ControlKind.CHOICE,
                        options=('NewsFlow Viral News', 'Clean Editorial',
                                 'Classic', 'Sample News Style')),
            ControlSpec("ratio", "Video Ratio", ControlKind.CHOICE,
                        options=("9:16", "16:9", "1:1")),
            ControlSpec("resolution", "Resolution", ControlKind.CHOICE,
                        options=("720x1280", "1080x1920", "1440x2560")),
            ControlSpec("fps", "FPS", ControlKind.CHOICE,
                        options=("30", "24", "60")),
            ControlSpec("blur_background", "Blur Background Fill", ControlKind.BOOL,
                        default=True),
        ),
    ),
    SectionSpec(
        key="script",
        title="Script Settings",
        controls=(
            ControlSpec("prompt", "Prompt Editor", ControlKind.MULTILINE, default=""),
            ControlSpec("voice_emotion_ai", "AI Voice Emotion", ControlKind.BOOL,
                        default=True),
            ControlSpec("voice_emotion_profile", "Voice Emotion Profile", ControlKind.CHOICE,
                        options=("auto", "urgent", "warm", "serious",
                                 "dramatic", "calm_explainer")),
            ControlSpec("temperature", "Temperature", ControlKind.FLOAT,
                        default=0.7, minimum=0.0, maximum=2.0, step=0.1),
            ControlSpec("max_tokens", "Max Tokens", ControlKind.INT,
                        default=2048, minimum=1, maximum=32000, step=1),
        ),
    ),
    SectionSpec(
        key="voice",
        title="Voice Settings",
        controls=(
            ControlSpec("provider", "Voice Provider", ControlKind.CHOICE,
                        options=("ElevenLabs", "Vbee", "FPT AI", "Azure TTS")),
            ControlSpec("voice", "Voice", ControlKind.TEXT, default=""),
            ControlSpec("speed", "Speed", ControlKind.FLOAT,
                        default=1.0, minimum=0.5, maximum=2.0, step=0.1),
            ControlSpec("pitch", "Pitch", ControlKind.FLOAT,
                        default=1.0, minimum=0.5, maximum=2.0, step=0.1),
            ControlSpec("emotion", "Emotion", ControlKind.TEXT, default=""),
        ),
    ),
    SectionSpec(
        key="image",
        title="Image Settings",
        controls=(
            ControlSpec("source_priority", "Image Source Priority", ControlKind.CHOICE,
                        options=("Article Images", "Related Images", "AI Images")),
            ControlSpec("ai_model", "AI Image Model", ControlKind.CHOICE,
                        options=("GPT Image", "Flux", "SDXL", "Ideogram", "Recraft")),
        ),
    ),
    SectionSpec(
        key="edit",
        title="AI Edit Settings",
        controls=(
            ControlSpec("ai_features_enabled", "AI Mode", ControlKind.BOOL,
                        default=True),
            ControlSpec("ai_auto_edit_enabled", "AI Auto Edit", ControlKind.BOOL,
                        default=True),
            ControlSpec("ai_auto_edit_mode", "AI Edit Mode", ControlKind.CHOICE,
                        options=("balanced", "safe", "aggressive")),
            ControlSpec("ai_auto_edit_timeout_sec", "AI Edit Timeout", ControlKind.INT,
                        default=45, minimum=5, maximum=180, step=1),
            ControlSpec("ai_review_after_render", "AI Review After Render",
                        ControlKind.BOOL, default=False),
            ControlSpec("ai_review_frame_count", "AI Review Frames",
                        ControlKind.INT, default=8, minimum=1, maximum=12,
                        step=1),
            ControlSpec("ai_quality_threshold", "AI Quality Threshold",
                        ControlKind.INT, default=78, minimum=50, maximum=100,
                        step=1),
            ControlSpec("ai_rerender_attempts", "AI Rerender Attempts",
                        ControlKind.INT, default=0, minimum=0, maximum=3,
                        step=1),
        ),
    ),
    SectionSpec(
        key="subtitle",
        title="Subtitle Settings",
        controls=(
            ControlSpec("enabled", "Show Subtitles", ControlKind.BOOL, default=True),
            ControlSpec("style", "Subtitle Style", ControlKind.CHOICE,
                        options=("Classic", "Karaoke", "Word-by-Word")),
            ControlSpec("highlight_current_word", "Highlight Spoken Word", ControlKind.BOOL,
                        default=False),
            ControlSpec("font", "Font", ControlKind.TEXT, default="Inter"),
            ControlSpec("font_size", "Font Size", ControlKind.INT,
                        default=BODY_SUBTITLE_FONT_SIZE, minimum=8, maximum=200, step=1),
            ControlSpec("animation", "Animation", ControlKind.CHOICE,
                        options=("None", "Fade", "Pop", "Slide")),
            ControlSpec("position", "Position", ControlKind.CHOICE,
                        options=("Lower safe", "Center", "Top")),
            ControlSpec("max_lines", "Max Lines", ControlKind.INT,
                        default=BODY_SUBTITLE_MAX_LINES, minimum=1, maximum=4, step=1),
            ControlSpec("box", "Background Box", ControlKind.BOOL, default=False),
            ControlSpec("stroke_width", "Stroke Width", ControlKind.INT,
                        default=BODY_SUBTITLE_STROKE_WIDTH, minimum=0, maximum=12, step=1),
            ControlSpec("highlight_color", "Highlight Color", ControlKind.TEXT,
                        default="#ffd60a"),
            ControlSpec("stroke", "Stroke", ControlKind.BOOL, default=True),
            ControlSpec("shadow", "Shadow", ControlKind.BOOL, default=True),
        ),
    ),
    SectionSpec(
        key="overlay",
        title="Overlay Settings",
        controls=(
            ControlSpec("banner_enabled", "Top Banner", ControlKind.BOOL,
                        default=False),
            ControlSpec("banner_style", "Banner Style", ControlKind.CHOICE,
                        options=("Compact", "Full width", "None")),
            ControlSpec("banner_color", "Banner Color", ControlKind.TEXT,
                        default="#ff7a00"),
            ControlSpec("banner_max_chars", "Banner Max Chars", ControlKind.INT,
                        default=54, minimum=20, maximum=140, step=1),
            ControlSpec("banner_font_size", "Banner Font Size", ControlKind.INT,
                        default=30, minimum=12, maximum=96, step=1),
            ControlSpec("source_bar_enabled", "Source Bar", ControlKind.BOOL,
                        default=True),
            ControlSpec("source_bar_position", "Source Position", ControlKind.CHOICE,
                        options=("Top left", "Top", "Bottom", "Hidden")),
            ControlSpec("source_bar_opacity", "Source Background Opacity",
                        ControlKind.FLOAT, default=0.0, minimum=0.0, maximum=1.0,
                        step=0.05),
            ControlSpec("source_bar_font_size", "Source Font Size", ControlKind.INT,
                        default=12, minimum=10, maximum=64, step=1),
            ControlSpec("progress_bar", "Progress Bar", ControlKind.BOOL,
                        default=False),
            ControlSpec("number_popups", "Number Popups", ControlKind.BOOL,
                        default=False),
            ControlSpec(
                "branded_overlay_enabled", "Brand Bug",
                ControlKind.BOOL, default=True,
            ),
            ControlSpec(
                "branded_overlay_style", "Graphic Package Style",
                ControlKind.CHOICE,
                options=("Brand Bug", "News Graphic Package", "Compact Brand Strip"),
            ),
            ControlSpec("branded_overlay_label", "Brand Label", ControlKind.TEXT,
                        default="NEWS"),
            ControlSpec("branded_overlay_color", "Brand Color", ControlKind.TEXT,
                        default="#10a66a"),
            ControlSpec(
                "branded_overlay_date_badge", "Date Badge", ControlKind.BOOL,
                default=False,
            ),
            ControlSpec(
                "branded_overlay_map_background", "World Map Background",
                ControlKind.BOOL, default=False,
            ),
        ),
    ),
    SectionSpec(
        key="motion",
        title="Motion Settings",
        controls=(
            ControlSpec("image_motion_enabled", "Image Motion", ControlKind.BOOL,
                        default=True),
            ControlSpec("image_motion_style", "Motion Style", ControlKind.CHOICE,
                        options=("Zoom + Slide", "Zoom only", "Slide alternate",
                                 "Slide left", "Slide right", "Slide up",
                                 "Slide down", "None")),
            ControlSpec("image_fit_mode", "Image Fit Mode", ControlKind.CHOICE,
                        options=("Fit with blur background", "Cover crop")),
            ControlSpec("zoom_intensity", "Zoom Intensity", ControlKind.CHOICE,
                        options=("Gentle", "Strong", "Off"), default="Gentle"),
            ControlSpec("scene_cut_seconds", "Scene Cut Seconds", ControlKind.FLOAT,
                        default=6.0, minimum=6.0, maximum=12.0, step=0.5),
        ),
    ),
    SectionSpec(
        key="thumbnail",
        title="Thumbnail Settings",
        controls=(
            ControlSpec("model", "Thumbnail Model", ControlKind.CHOICE,
                        options=("GPT Image", "Flux", "SDXL", "Recraft")),
            ControlSpec("auto_thumbnail", "Auto Thumbnail", ControlKind.BOOL, default=True),
            ControlSpec("auto_headline", "Auto Headline", ControlKind.BOOL, default=True),
            ControlSpec("auto_highlight", "Auto Highlight", ControlKind.BOOL, default=False),
            ControlSpec("template", "Template", ControlKind.TEXT, default="default"),
        ),
    ),
    SectionSpec(
        key="render",
        title="Render Settings",
        controls=(
            ControlSpec("quality_preset", "Quality Preset", ControlKind.CHOICE,
                        options=("Balanced", "High", "Draft")),
            ControlSpec("crf", "CRF", ControlKind.INT,
                        default=26, minimum=16, maximum=32, step=1),
            ControlSpec("hardware_accel", "Hardware Acceleration", ControlKind.BOOL, default=True),
            ControlSpec("gpu", "GPU", ControlKind.TEXT, default="auto"),
            ControlSpec("cpu", "CPU", ControlKind.TEXT, default="auto"),
            ControlSpec("render_threads", "Render Threads", ControlKind.INT,
                        default=4, minimum=1, maximum=64, step=1),
            ControlSpec("ffmpeg_preset", "FFmpeg Preset", ControlKind.CHOICE,
                        options=("ultrafast", "superfast", "veryfast", "faster",
                                 "fast", "medium", "slow", "slower",
                                 "veryslow")),
            ControlSpec("bitrate", "Bitrate", ControlKind.TEXT, default="4M"),
        ),
    ),
    SectionSpec(
        key="pipeline",
        title="Auto Pipeline",
        controls=(
            ControlSpec("auto_script", "Auto Generate Script", ControlKind.BOOL, default=True),
            ControlSpec("auto_voice", "Auto Generate Voice", ControlKind.BOOL, default=True),
            ControlSpec(
                "auto_thumbnail", "Auto Generate Thumbnail", ControlKind.BOOL, default=True
            ),
            ControlSpec("auto_timeline", "Auto Create Timeline", ControlKind.BOOL, default=True),
            ControlSpec("auto_render", "Auto Render", ControlKind.BOOL, default=False),
            ControlSpec("auto_publish", "Auto Publish", ControlKind.BOOL, default=False),
        ),
    ),
)
