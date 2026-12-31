"""Independent pipeline stages: probe -> asr -> translate -> tts -> render.

Each stage is a small class that takes a :class:`PipelineContext` and the typed
artifacts of the previous stages, and returns its own typed artifact. Stages do
not hold a reference to the orchestrator, so they can be exercised in isolation.
"""

from app.core.auto_translate.stages.asr import AsrStage
from app.core.auto_translate.stages.probe import ProbeStage
from app.core.auto_translate.stages.render import RenderStage
from app.core.auto_translate.stages.translate import TranslateStage
from app.core.auto_translate.stages.tts import TtsStage

__all__ = [
    "ProbeStage",
    "AsrStage",
    "TranslateStage",
    "TtsStage",
    "RenderStage",
]
