from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(slots=True)
class AiRequest:
    prompt: str
    system: str = ""
    temperature: float = 0.4
    max_tokens: int = 4096


@dataclass(slots=True)
class AiResponse:
    text: str
    provider: str
    usage: dict | None = None


class AiProviderBase(ABC):
    name = "base"

    @abstractmethod
    def generate(self, request: AiRequest) -> AiResponse:
        raise NotImplementedError
