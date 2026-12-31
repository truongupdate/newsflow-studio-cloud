from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass(slots=True)
class VideoGenerationRequest:
    prompt: str
    output_dir: str
    mode: str = "text_to_video"
    ratio: str = "16:9"
    duration_seconds: int = 6
    seed: int | None = None
    negative_prompt: str = ""
    metadata: dict = field(default_factory=dict)


@dataclass(slots=True)
class VideoGenerationResult:
    provider: str
    status: str
    output_paths: list[str] = field(default_factory=list)
    message: str = ""


class VideoProviderBase(ABC):
    name = "base"

    @abstractmethod
    def generate(self, request: VideoGenerationRequest) -> VideoGenerationResult:
        raise NotImplementedError
