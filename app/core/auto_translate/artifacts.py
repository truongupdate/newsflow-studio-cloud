"""Typed outputs that flow between pipeline stages.

Each stage consumes the artifacts of the stages before it and produces its own.
Using explicit dataclasses (instead of an untyped ``dict[str, str]``) makes the
data contract between ``probe -> asr -> translate -> tts -> render`` explicit and
keeps every stage testable in isolation.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class ProbeResult:
    """Output of the probe stage: source media facts."""

    video_meta: Any
    source_duration: float
    original_audio: Path


@dataclass(slots=True)
class AsrResult:
    """Output of the ASR stage: source transcript and subtitle."""

    transcript_json: Path
    source_srt: Path
    source_language: str


@dataclass(slots=True)
class TranslateResult:
    """Output of the translate stage: target-language segments and subtitles."""

    translated_json: Path
    translated_srt: Path
    translated_ass: Path


@dataclass(slots=True)
class TtsResult:
    """Output of the TTS/audio stage."""

    voice_timeline_json: str
    full_voice_track: str
    final_audio: Path


@dataclass(slots=True)
class RenderResult:
    """Output of the render stage and the artifacts the evaluator needs."""

    round_video: Path
    processed_video: str
    text_region_timeline_json: str
    text_removal_report_json: str
    subtitle_ass: str
    subtitle_srt: str

    def to_artifacts(self) -> dict[str, str]:  # pragma: no cover - convenience
        return {
            "round_video": str(self.round_video),
            "processed_video": str(self.processed_video),
            "text_region_timeline_json": self.text_region_timeline_json,
            "text_removal_report_json": self.text_removal_report_json,
            "subtitle_ass": self.subtitle_ass,
            "subtitle_srt": self.subtitle_srt,
        }


@dataclass(slots=True)
class RoundArtifacts:
    """All artifacts produced for a single round, indexed for the evaluator."""

    values: dict[str, str] = field(default_factory=dict)

    def __getitem__(self, key: str) -> str:
        return self.values[key]

    def get(self, key: str, default: str = "") -> str:
        return self.values.get(key, default)
