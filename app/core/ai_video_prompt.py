from __future__ import annotations

from dataclasses import dataclass

from app.providers.ai_base import AiProviderBase, AiRequest
from app.providers.local_provider import LocalMockProvider

PROMPT_TEMPLATE = """Scene {index:02d}:
Duration: {duration} seconds
Visual: {visual}
Character: {character}
Action: {action}
Camera: {camera}
Lighting: {lighting}
Mood: {mood}
Style: {style}
Voice-over: {voice_over}
Subtitle: {subtitle}
Negative prompt: {negative}
"""


@dataclass(slots=True)
class PromptGeneratorInput:
    topic: str
    language: str = "English"
    duration_seconds: int = 60
    scene_count: int = 5
    style: str = "cinematic documentary"
    audience: str = "general audience"
    platform: str = "YouTube Shorts"
    fixed_character: str = ""
    has_reference_image: bool = False
    has_audio_or_script: bool = False


class AiVideoPromptGenerator:
    def __init__(self, provider: AiProviderBase | None = None):
        self.provider = provider or LocalMockProvider()

    def generate(self, data: PromptGeneratorInput) -> str:
        scene_duration = max(2, int(data.duration_seconds / max(data.scene_count, 1)))
        scenes = []
        for index in range(1, data.scene_count + 1):
            scenes.append(
                PROMPT_TEMPLATE.format(
                    index=index,
                    duration=scene_duration,
                    visual=f"{data.topic}, clear subject, platform-ready composition",
                    character=data.fixed_character or "No fixed character",
                    action="A concise story beat with visible cause and effect",
                    camera="smooth tracking shot, stable framing",
                    lighting="cinematic but readable lighting",
                    mood="engaging, informative",
                    style=data.style,
                    voice_over=f"One short {data.language} narration line for {data.audience}.",
                    subtitle="Short subtitle, maximum one line",
                    negative="low quality, watermark, unreadable text, identity drift, distorted anatomy",
                )
            )
        return "\n".join(scenes)

    def build_ai_prompt(self, data: PromptGeneratorInput) -> str:
        scene_duration = max(2, int(data.duration_seconds / max(data.scene_count, 1)))
        character_line = (
            f"Keep a fixed, consistent character across every scene: {data.fixed_character}."
            if data.fixed_character
            else "No fixed character unless the topic clearly requires one."
        )
        reference_line = (
            "A reference image is available; respect its composition and identity."
            if data.has_reference_image
            else "No reference image; design the visuals from the topic."
        )
        script_line = (
            "An audio script already exists; align voice-over lines to it."
            if data.has_audio_or_script
            else "No script provided; write concise original voice-over lines."
        )
        return (
            "Create professional AI video prompts with this exact scene format: "
            "Scene, Duration, Visual, Character, Action, Camera, Lighting, Mood, Style, "
            "Voice-over, Subtitle, Negative prompt.\n"
            f"Topic: {data.topic}\n"
            f"Platform: {data.platform}\n"
            f"Total duration: {data.duration_seconds} seconds across {data.scene_count} scenes "
            f"(~{scene_duration}s each)\n"
            f"Style: {data.style}\n"
            f"Audience: {data.audience}\n"
            f"Voice-over language: {data.language}\n"
            f"{character_line}\n"
            f"{reference_line}\n"
            f"{script_line}\n"
            "Always include a negative prompt that blocks low quality, watermark, "
            "unreadable text, identity drift and distorted anatomy.\n"
        )

    def generate_with_ai(self, data: PromptGeneratorInput) -> str:
        prompt = self.build_ai_prompt(data)
        text = self.provider.generate(AiRequest(prompt=prompt)).text
        if not text or not text.strip():
            return self.generate(data)
        return text.strip()
