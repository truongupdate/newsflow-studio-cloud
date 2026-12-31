from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal


AspectPreset = Literal["source", "16:9", "9:16", "1:1"]
SubtitlePositionMode = Literal["bottom", "center-bottom", "custom"]
SubtitleMaskMode = Literal["off", "box", "blur", "crop-pad"]


@dataclass(slots=True)
class VideoTransformConfig:
    aspect_preset: AspectPreset = "source"
    crop: str = ""
    scale_width: int | None = None
    scale_height: int | None = None
    pad_color: str = "black"
    blur_background: bool = False
    flip_horizontal: bool = False
    watermark_path: str = ""
    watermark_margin: int = 24
    intro_path: str = ""
    outro_path: str = ""
    zoom_keyframes: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "VideoTransformConfig":
        return cls(**{key: data[key] for key in data if key in cls.__dataclass_fields__})

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class AudioMixConfig:
    original_audio_volume: float = 1.0
    dub_audio_volume: float = 1.35
    background_music_volume: float = 0.25
    bgm_path: str = ""
    dub_path: str = ""
    dub_offset_ms: int = 0
    fade_in_ms: int = 0
    fade_out_ms: int = 0
    amix_normalize: bool = False
    mute_original_audio: bool = False
    duck_original_audio_when_dub: bool = True
    normalize_loudness: bool = False
    source_separation_provider: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AudioMixConfig":
        payload = {
            "original_audio_volume": data.get("original_audio_volume", data.get("original_gain", 1.0)),
            "dub_audio_volume": data.get("dub_audio_volume", data.get("dub_gain", 1.0)),
            "background_music_volume": data.get("background_music_volume", data.get("bgm_gain", 0.25)),
            "bgm_path": data.get("bgm_path", ""),
            "dub_path": data.get("dub_path", ""),
            "dub_offset_ms": data.get("dub_offset_ms", 0),
            "fade_in_ms": data.get("fade_in_ms", 0),
            "fade_out_ms": data.get("fade_out_ms", 0),
            "amix_normalize": data.get("amix_normalize", False),
            "mute_original_audio": data.get("mute_original_audio", False),
            "duck_original_audio_when_dub": data.get("duck_original_audio_when_dub", True),
            "normalize_loudness": data.get("normalize_loudness", False),
            "source_separation_provider": data.get("source_separation_provider", ""),
        }
        return cls(**payload)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def original_gain(self) -> float:
        return 0.0 if self.mute_original_audio else float(self.original_audio_volume)

    @original_gain.setter
    def original_gain(self, value: float) -> None:
        self.original_audio_volume = float(value)

    @property
    def dub_gain(self) -> float:
        return float(self.dub_audio_volume)

    @dub_gain.setter
    def dub_gain(self, value: float) -> None:
        self.dub_audio_volume = float(value)

    @property
    def bgm_gain(self) -> float:
        return float(self.background_music_volume)

    @bgm_gain.setter
    def bgm_gain(self, value: float) -> None:
        self.background_music_volume = float(value)


@dataclass(slots=True)
class RenderConfig:
    output_path: str = ""
    quality: Literal["preview", "final"] = "preview"
    encoder: str = "libx264"
    crf: int = 23
    preset: str = "medium"
    fps: float | None = None
    burn_subtitles: bool = False
    subtitle_path: str = ""
    use_gpu: bool = False
    preview_seconds: int = 30
    use_timeline_range: bool = False
    clip_start_ms: int = 0
    clip_end_ms: int | None = None
    expected_output_duration_ms: int | None = None
    subtitle_font: str = "Arial"
    subtitle_font_size: int = 0
    subtitle_outline: float = 3.0
    subtitle_shadow: float = 1.2
    subtitle_margin_bottom: int = 0
    subtitle_position_mode: SubtitlePositionMode = "bottom"
    subtitle_custom_y: int | None = None
    subtitle_background_box: bool = True
    subtitle_box_opacity: int = 96
    subtitle_region_blur_enabled: bool = True
    subtitle_region_blur_strength: int = 6
    subtitle_region_blur_darken: float = 0.08
    subtitle_region_padding_x: int = 18
    subtitle_region_padding_y: int = 10
    old_subtitle_mask_enabled: bool = False
    old_subtitle_mask_mode: SubtitleMaskMode = "off"
    old_subtitle_mask_x: int = 0
    old_subtitle_mask_y: int = 0
    old_subtitle_mask_width: int = 0
    old_subtitle_mask_height: int = 0
    old_subtitle_mask_blur_strength: int = 10
    old_subtitle_mask_color: str = "black"
    subtitle_canvas_width: int | None = None
    subtitle_canvas_height: int | None = None
    subtitle_region_blur_expr: str = ""
    # When > 0, a source that would otherwise pass through at its native size is
    # upscaled (aspect-preserving, never downscaled) so its shorter side reaches
    # this many pixels. 0 disables it. Ignored when an aspect preset or explicit
    # scale is already set.
    min_output_short_side: int = 0

    @classmethod
    def preview(cls, output_path: str) -> "RenderConfig":
        return cls(output_path=output_path, quality="preview", crf=30, preset="veryfast", preview_seconds=30)

    @classmethod
    def final(cls, output_path: str) -> "RenderConfig":
        return cls(output_path=output_path, quality="final", crf=18, preset="medium", preview_seconds=0)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RenderConfig":
        return cls(**{key: data[key] for key in data if key in cls.__dataclass_fields__})

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        for key in ("subtitle_canvas_width", "subtitle_canvas_height", "subtitle_region_blur_expr"):
            payload.pop(key, None)
        return payload

    def normalized_clip_start_ms(self) -> int:
        return max(int(self.clip_start_ms or 0), 0)

    def normalized_clip_end_ms(self) -> int | None:
        if self.clip_end_ms is None:
            return None
        return max(int(self.clip_end_ms), self.normalized_clip_start_ms())

    def clip_duration_ms(self) -> int | None:
        end_ms = self.normalized_clip_end_ms()
        if end_ms is None:
            return None
        return max(end_ms - self.normalized_clip_start_ms(), 0)
